"""The integration suite's shared ground: one real Postgres, migrated and provisioned by
the deploy's own entry points, and the service's real application on each web stack.

The service is served by one of two stacks — FastAPI over SQLAlchemy, Django REST Framework
over Django ORM — and this suite holds both to the same tests, side by side on one
database. It is built by one tool, as every database is — Alembic's here — and the Django
stack serves from it with no migration step of its own: `test_migration_stacks.py` holds
the two tools to the same catalog, which is what makes one tool's database as good as the
other's.
"""

from __future__ import annotations

import datetime
import json
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import django.conf
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from holahost_django import close_pool
from holahost_http import ASGIApp
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import Engine, create_engine, text
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.rabbitmq import RabbitMqContainer
from tests._support import lock_invariant
from tests._support.compose import broker_account, broker_image
from tests._support.db import AsOwner, build_test_uow, owner_transaction
from tests._support.migrate import run_migrate, superuser_env

from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope
from scripts.provision_app_role import provision

# A dedicated, unprivileged role for integration tests. testcontainers' default
# connection is a Postgres superuser, and a superuser bypasses row-level security
# unconditionally — no policy, no FORCE ROW LEVEL SECURITY, can change that.
# Tests must run as a non-superuser role or RLS enforcement is never actually
# exercised, only assumed. The role is created by the very same code the deploy runs
# (`scripts/provision_app_role.py`), so what these tests exercise is the real
# provisioning, not a test-local imitation of it that could drift from it.
_APP_ROLE = "rag_documents_app"
_APP_ROLE_PASSWORD = "rag-documents-app-test-only"  # test-only, not a real secret

_KID = "kid-1"

UNREACHABLE_BROKER_URL = "amqp://guest:guest@127.0.0.1:1//"

# Not tempfile.TemporaryDirectory(): that auto-deletes on context exit, forcing a full
# model re-download every run. A stable subdirectory under the real system temp dir
# (tempfile.gettempdir(), not a literal "/tmp/..." string — S108) persists the
# ~100+ MB model across test runs, matching FastembedEmbeddingModel's own real
# production caching behavior — loaded once per process into a volume.
_EMBEDDING_CACHE_DIR = str(Path(tempfile.gettempdir()) / "rag-documents-test-fastembed-cache")


def _provision_app_role(superuser_dsn: str) -> None:
    """Create the unprivileged app role by running the deploy's own provisioning script.

    `pytest.MonkeyPatch.context()`, not a session-scoped fixture: those undo only at the
    end of the run, and a bare `pytest` collects `tests/integration/` before `tests/unit/`,
    so the container's random port would leak into `tests/unit/config/test_settings.py`,
    which asserts the fixed `postgres:5432`. These variables are needed for the single
    `provision()` below and nothing after it.
    """
    with pytest.MonkeyPatch.context() as mp:
        for name, value in superuser_env(superuser_dsn).items():
            mp.setenv(name, value)
        mp.setenv("POSTGRES_USER", _APP_ROLE)
        mp.setenv("POSTGRES_PASSWORD", _APP_ROLE_PASSWORD)
        provision()

    # TRUNCATE is for the _truncate_after test-isolation fixture below, not something the
    # application itself does — it bypasses RLS entirely (whole-table, not row-filtered), which
    # is exactly what test cleanup wants and exactly why `provision()` does not grant it. Granted
    # here, separately, so the privileges the deploy actually hands the app role stay honest.
    engine = create_engine(superuser_dsn)
    with engine.connect() as conn:
        conn.execute(text(f"GRANT TRUNCATE ON documents, chunks, document_sources TO {_APP_ROLE}"))
        conn.commit()
    engine.dispose()


def _as_app_role(superuser_dsn: str) -> str:
    parsed = urlsplit(superuser_dsn)
    netloc = f"{_APP_ROLE}:{_APP_ROLE_PASSWORD}@{parsed.hostname}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


@pytest.fixture(scope="session")
def _dsns() -> Iterator[tuple[str, str]]:
    with PostgresContainer("pgvector/pgvector:pg16") as pg:
        # driver="psycopg" so the fixture hands out the same shape `config.settings` builds —
        # 'postgresql+psycopg://...', dialect included — and nothing downstream has to rewrite it.
        superuser_dsn = pg.get_connection_url(driver="psycopg")
        # The deploy's own two steps, in the deploy's order: `scripts.migrate` — here for
        # the FastAPI stack, so Alembic builds the schema — then role provisioning.
        run_migrate(web_stack="fastapi", superuser_dsn=superuser_dsn)
        _provision_app_role(superuser_dsn)
        # Not the deploy's: every write the suite makes is checked to be under its
        # document's lock (`tests/_support/lock_invariant.py`).
        lock_invariant.install(superuser_dsn)
        yield superuser_dsn, _as_app_role(superuser_dsn)


@pytest.fixture(scope="session")
def pg_dsn(_dsns: tuple[str, str]) -> str:
    return _dsns[1]


@pytest.fixture(scope="session")
def broker() -> Iterator[RabbitMqContainer]:
    """A real RabbitMQ — the image and the account `docker-compose.yml` runs — for the tests
    that are about what only a broker shows. Started on first use: the rest of the suite
    runs on a queue double and never pays for it."""
    user, password = broker_account()
    with RabbitMqContainer(broker_image(), username=user, password=password) as container:
        yield container


def broker_url(container: RabbitMqContainer) -> str:
    """Read anew each time: a restarted container may be given another host port."""
    user, password = broker_account()
    host = container.get_container_host_ip()
    port = container.get_exposed_port(container.port)
    return f"amqp://{user}:{password}@{host}:{port}//"


@pytest.fixture(scope="session")
def superuser_dsn(_dsns: tuple[str, str]) -> str:
    """For the tests that are *about* the elevated identity — a superuser bypassing RLS
    (test_migration_applies.py), and the migration step itself. Every other test must use
    `pg_dsn`/`uow`, which are the unprivileged role RLS is actually meant to restrict."""
    return _dsns[0]


@pytest.fixture(scope="session")
def uow(pg_dsn: str) -> Iterator[SqlAlchemyUnitOfWork]:
    unit = build_test_uow(pg_dsn)
    try:
        yield unit
    finally:
        unit.dispose()


@pytest.fixture
def as_owner(uow: SqlAlchemyUnitOfWork) -> AsOwner:
    """`with as_owner("user-1"):` — a transaction of `uow` scoped to that owner.

    The SQLAlchemy stack's, like `uow` itself; a module that tests the Django adapters
    shadows both.
    """
    scope = SqlAlchemyOwnerScope(uow)
    return lambda owner: owner_transaction(uow, scope, owner)


@pytest.fixture(scope="session")
def _truncation_engine(pg_dsn: str) -> Iterator[Engine]:
    engine = create_engine(pg_dsn)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _truncate_after(_truncation_engine: Engine) -> Iterator[None]:
    """Empty every table after every test, whichever stack's adapters the test used.

    On a connection of its own rather than through the `uow` fixture: the modules that
    test the Django adapters define a `uow` of their own, on Django's connection, and
    cleanup must not depend on which one a test happened to ask for.
    """
    yield
    with _truncation_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE documents, chunks, document_sources CASCADE"))


# ---- A token issuer, for the real application -------------------------------------------
#
# Self-contained JWT/JWKS fixtures. They do not reuse holahost-auth's own conftest
# fixtures: pytest's conftest discovery only walks ancestor directories of the test being
# run, and that file lives in a sibling package's tree. A stdlib `http.server` in a
# background thread needs neither a new dev dependency nor cross-package `pytest_plugins`
# wiring, and `pyjwt`/`cryptography` are already available through holahost-auth.


@pytest.fixture(scope="session")
def _rsa_keypair() -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


@pytest.fixture(scope="session")
def jwks_url(_rsa_keypair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]) -> Iterator[str]:
    """A real HTTP JWKS endpoint serving one fixed RS256 key, for the test session."""
    _, public_key = _rsa_keypair
    jwk: dict[str, Any] = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk["kid"] = _KID
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    body = json.dumps({"keys": [jwk]}).encode()

    class _JwksHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass  # silence request logging — keeps test output readable

    server = HTTPServer(("127.0.0.1", 0), _JwksHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/jwks.json"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(scope="session")
def make_token(
    _rsa_keypair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> Callable[..., str]:
    private_key, _ = _rsa_keypair

    def _make(*, sub: str, client_id: str) -> str:
        now = datetime.datetime.now(tz=datetime.UTC)
        claims = {
            "iss": "auth",
            "aud": "rag-documents",
            "sub": sub,
            "client_id": client_id,
            "iat": int(now.timestamp()),
            "exp": int((now + datetime.timedelta(minutes=5)).timestamp()),
        }
        return pyjwt.encode(claims, private_key, algorithm="RS256", headers={"kid": _KID})

    return _make


# ---- The real application, on each web stack ---------------------------------------------


def service_env(pg_dsn: str, jwks_url: str) -> dict[str, str]:
    """The environment a process of this service starts in — what a dev `.env` holds.

    `Settings` assembles the connection itself from these parts rather than reading one
    pre-built DATABASE_URL, so the testcontainers-assigned host and port are supplied the
    same way.
    """
    dsn_parts = urlsplit(pg_dsn)
    assert dsn_parts.username and dsn_parts.password and dsn_parts.hostname and dsn_parts.port
    return {
        "ENV": "dev",
        "POSTGRES_USER": dsn_parts.username,
        "POSTGRES_PASSWORD": dsn_parts.password,
        "POSTGRES_DB": dsn_parts.path.lstrip("/"),
        "POSTGRES_HOST": dsn_parts.hostname,
        "POSTGRES_PORT": str(dsn_parts.port),
        "EMBEDDING_MODEL": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "EMBEDDING_CACHE_DIR": _EMBEDDING_CACHE_DIR,
        "CHUNK_WINDOW_TOKENS": "120",
        "CHUNK_OVERLAP_TOKENS": "16",
        "SEARCH_TOP_K": "5",
        "SIMILARITY_THRESHOLD": "0.30",
        "MAX_QUERY_LENGTH": "4000",
        "RATE_LIMIT_USER_INGEST": "60",
        "RATE_LIMIT_USER_READ": "600",
        "RATE_LIMIT_SERVICE_INGEST": "60",
        "RATE_LIMIT_SERVICE_READ": "600",
        "RATE_LIMIT_USER_STATUS": "3600",
        "RATE_LIMIT_SERVICE_STATUS": "3600",
        # A broker nothing listens on: the end-to-end suites run on a queue double
        # (`tests/_support/worker.py`), so an upload that reaches the real adapter is one a
        # test forgot to give the double — and it answers `503` rather than pass quietly.
        # The tests that are about a real broker start one of their own.
        "BROKER_URL": UNREACHABLE_BROKER_URL,
        "JWT_CLOCK_SKEW_SECONDS": "30",
        "JWKS_URL": jwks_url,
        "EXPECTED_ALGORITHM": "RS256",
        "EXPECTED_ISSUER": "auth",
        "EXPECTED_AUDIENCE": "rag-documents",
    }


@contextmanager
def _service_env(pg_dsn: str, jwks_url: str) -> Iterator[None]:
    """`service_env`, in this process's environment, for the length of one import.

    `pytest.MonkeyPatch.context()`, not a session-scoped fixture: these variables are read
    once, while a stack's entry point is imported, and a session-scoped patch would hold
    them until the whole run's teardown — late enough to leak this container's random port
    into `tests/unit/config/test_settings.py`, which asserts the fixed `postgres:5432`.
    """
    with pytest.MonkeyPatch.context() as mp:
        for name, value in service_env(pg_dsn, jwks_url).items():
            mp.setenv(name, value)
        yield


@pytest.fixture(scope="session")
def fastapi_app(pg_dsn: str, jwks_url: str) -> FastAPI:
    """The FastAPI stack's application, as its entry point builds it.

    Session-scoped, not per-test: the composition's `@lru_cache` singletons
    (`get_settings`/`get_engine`/`get_embedding_model`/...) live for the whole process once
    built — matching how `bootstrap()` is meant to run exactly once per real process. One
    real app, one real environment, shared by every test; auth tokens are cheap to mint
    per test instead.
    """
    with _service_env(pg_dsn, jwks_url):
        # Import (not call) bootstrap — the module-level `app = bootstrap()` statement in
        # scripts/bootstrap_fastapi.py already runs bootstrap() exactly once, on this very
        # import, which is why env vars must still be set at this point. Calling bootstrap()
        # again here would build a redundant second FastAPI app (the @lru_cache singletons
        # make it cheap, but it's pointless duplication and logs a second,
        # misleadingly-instant "startup_completed" event).
        from scripts.bootstrap_fastapi import app as built_app

    return built_app


@pytest.fixture(scope="session")
def django_app(pg_dsn: str, jwks_url: str) -> Iterator[ASGIApp]:
    """The Django stack's application, as its entry point builds it — on the suite's one
    database, under the unprivileged role.

    No migration step of Django's precedes it: serving reads no migration record, and the
    schema Alembic built is the one Django's migrations build (`test_migration_stacks.py`).

    Also what sets Django up for this test process, once — its settings cannot be
    replaced. So every test that touches the Django adapters depends on this fixture,
    directly or through one built on it, and imports them inside the test: the ORM's models
    cannot be imported before this has run.
    """
    if django.conf.settings.configured:
        pytest.fail(
            "Django was already configured in this process — by the unit suite's Django tests, "
            "with a database that does not exist. Run the integration suite on its own "
            "(`make test-int`) or first (a bare `pytest` collects it first)."
        )

    with _service_env(pg_dsn, jwks_url):
        from scripts.bootstrap_django import app as built_app

    yield built_app

    # The pool outlives the requests; close it before the container goes away, or its
    # worker threads log connection errors against a server that is no longer there.
    close_pool()
