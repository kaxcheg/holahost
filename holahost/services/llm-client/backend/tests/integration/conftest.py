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
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import django.conf
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from holahost_django import DjangoUnitOfWork, close_pool
from holahost_http import ASGIApp
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import Engine, create_engine, text
from testcontainers.community.postgres import PostgresContainer
from tests._support.db import build_test_uow, superuser_env
from tests._support.migrate import run_migrate
from tests._support.settings import SERVICE_ENV

from interface.http.api_base import SERVICE_NAME
from scripts.provision_app_role import provision

# A dedicated, unprivileged role for integration tests. testcontainers' default connection
# is a Postgres superuser, which may do anything: tests run as the role the deploy creates,
# holding only its grants, so a statement needing more fails here rather than in prod. The
# role is created by the very same code the deploy runs (`scripts/provision_app_role.py`), so
# what these tests exercise is the real provisioning, not a test-local imitation that could
# drift from it.
_APP_ROLE = "llm_client_app"
_APP_ROLE_PASSWORD = "llm-client-app-test-only"  # test-only, not a real secret

_KID = "kid-1"
_ISSUER = "auth"


def _provision_app_role(superuser_dsn: str) -> None:
    """Create the unprivileged app role by running the deploy's own provisioning script.

    `pytest.MonkeyPatch.context()`, not a session-scoped fixture: those undo only at the
    end of the run, and a bare `pytest` collects `tests/integration/` before `tests/unit/`,
    so the container's random port leaks into unit tests that assert the fixed
    `postgres:5432`. These variables are needed for the `provision()` below alone.
    """
    with pytest.MonkeyPatch.context() as mp:
        superuser_env(mp, superuser_dsn)
        mp.setenv("POSTGRES_USER", _APP_ROLE)
        mp.setenv("POSTGRES_PASSWORD", _APP_ROLE_PASSWORD)
        provision()
    # TRUNCATE is for `_truncate_after` below, not something the application does — `provision()`
    # deliberately does not grant it, so the privileges the deploy hands the app role stay honest.
    engine = create_engine(superuser_dsn)
    with engine.connect() as connection:
        connection.execute(text(f"GRANT TRUNCATE ON usage_records TO {_APP_ROLE}"))
        connection.commit()
    engine.dispose()


def _as_app_role(superuser_dsn: str) -> str:
    parsed = urlsplit(superuser_dsn)
    netloc = f"{_APP_ROLE}:{_APP_ROLE_PASSWORD}@{parsed.hostname}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


@pytest.fixture(scope="session")
def _dsns() -> Iterator[tuple[str, str]]:
    with PostgresContainer("postgres:16") as pg:
        # driver="psycopg": the suite itself looks into the database through SQLAlchemy —
        # to truncate, to read a catalog — and that is the spelling SQLAlchemy needs. The
        # service's own processes never see this string: they are handed its parts, and
        # each stack builds the connection its own way.
        superuser_dsn = pg.get_connection_url(driver="psycopg")
        # The deploy's own two steps, in the deploy's order: `scripts.migrate` — the
        # FastAPI stack's here, so Alembic builds the schema — then role provisioning.
        run_migrate(web_stack="fastapi", superuser_dsn=superuser_dsn)
        _provision_app_role(superuser_dsn)
        yield superuser_dsn, _as_app_role(superuser_dsn)


@pytest.fixture(scope="session")
def pg_dsn(_dsns: tuple[str, str]) -> str:
    return _dsns[1]


@pytest.fixture(scope="session")
def superuser_dsn(_dsns: tuple[str, str]) -> str:
    """Only for what the deploy runs elevated — migrations and checks on them. Every other test
    uses `pg_dsn`/`uow`, the unprivileged role the application runs as."""
    return _dsns[0]


@pytest.fixture(scope="session")
def uow(pg_dsn: str) -> Iterator[SqlAlchemyUnitOfWork]:
    unit = build_test_uow(pg_dsn)
    try:
        yield unit
    finally:
        unit.dispose()


@pytest.fixture
def django_uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    """The Django stack's unit of work — the peer of `uow`, which is SQLAlchemy's.

    Built per test and holding nothing: its connection is Django's own, which `django_app`
    is depended on for having set up.
    """
    del django_app
    return DjangoUnitOfWork()


@pytest.fixture(scope="session")
def _truncation_engine(pg_dsn: str) -> Iterator[Engine]:
    engine = create_engine(pg_dsn)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _truncate_after(_truncation_engine: Engine) -> Iterator[None]:
    """Empty the usage log after every test, whichever stack's adapters the test used.

    On a connection of its own rather than through `uow` or `django_uow`: cleanup must not
    depend on which stack's unit of work a test happened to ask for.
    """
    yield
    with _truncation_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE usage_records"))


# ---- A token issuer, for the real application -------------------------------------------
#
# Self-contained JWT/JWKS fixtures. They do not reuse holahost-auth's own conftest
# fixtures: pytest's conftest discovery only walks ancestor directories of the test being
# run, and that file lives in a sibling package's tree. A stdlib `http.server` in a
# background thread avoids both a new dev dependency and cross-package `pytest_plugins`
# wiring.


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
def make_token(_rsa_keypair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]) -> Callable[..., str]:
    private_key, _ = _rsa_keypair

    def _make(*, sub: str, client_id: str) -> str:
        now = datetime.datetime.now(tz=datetime.UTC)
        claims = {
            "iss": _ISSUER,
            "aud": SERVICE_NAME,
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

    `Settings` assembles `database_url` itself from these parts rather than reading one
    pre-built DSN, so the testcontainers-assigned host and port are supplied the same way.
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
        "JWKS_URL": jwks_url,
        "EXPECTED_ALGORITHM": "RS256",
        "EXPECTED_ISSUER": _ISSUER,
        "EXPECTED_AUDIENCE": SERVICE_NAME,
        "JWT_CLOCK_SKEW_SECONDS": "30",
        **SERVICE_ENV,
        "ANTHROPIC_API_KEY": "sk-e2e-test-only",
    }


@contextmanager
def _service_env(pg_dsn: str, jwks_url: str) -> Iterator[None]:
    """`service_env`, in this process's environment, for the length of one import.

    `pytest.MonkeyPatch.context()`, not a session-scoped fixture: a session-scoped patch
    holds these until the whole run's teardown, late enough to leak this container's random
    port into unit tests collected afterwards.
    """
    with pytest.MonkeyPatch.context() as mp:
        for name, value in service_env(pg_dsn, jwks_url).items():
            mp.setenv(name, value)
        yield


@pytest.fixture(scope="session")
def fastapi_app(pg_dsn: str, jwks_url: str) -> FastAPI:
    """The FastAPI stack's application, as its entry point builds it.

    Session-scoped, not per-test: the composition's `@lru_cache` singletons live for the
    whole process once built — matching how `bootstrap()` is meant to run exactly once per
    real process. One real app, one real environment, shared by every test; tokens are
    cheap to mint per test instead.
    """
    with _service_env(pg_dsn, jwks_url):
        # Import (not call) bootstrap — the module-level `app = bootstrap()` already runs it
        # exactly once, on this import, which is why the variables must still be set here.
        # Calling `bootstrap()` again would build a redundant second app and log a second,
        # misleadingly instant `startup_completed`.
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
