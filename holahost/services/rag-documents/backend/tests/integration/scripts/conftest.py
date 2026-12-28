"""Running the image's commands as processes of their own: the worker's, against a real
RabbitMQ and the suite's database.

The command is read from `docker-compose.yml` (`tests/_support/compose.py`), with this
interpreter in place of the image's `python` — the one change a test has to make.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import kombu.pools
import pytest
from sqlalchemy import create_engine, text
from testcontainers.community.rabbitmq import RabbitMqContainer
from tests._support.compose import worker_command
from tests.integration.conftest import broker_url, service_env

from application.dto.documents import CreateDocumentCmd
from application.use_cases.create_document import CreateDocumentUseCase
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.engine import build_engine
from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope
from infrastructure.queue.celery_app import QUEUE_NAME, build_publisher_app
from infrastructure.queue.indexing_queue import CeleryIndexingQueue

BACKEND_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _fresh_broker_connections() -> Iterator[None]:
    """kombu keeps its producer pools process-wide, keyed by the broker's URL: a test that
    restarted the broker would hand the next one dead connections."""
    kombu.pools.reset()  # type: ignore[no-untyped-call]
    yield
    kombu.pools.reset()  # type: ignore[no-untyped-call]


def process_env(
    stack: str, pg_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> dict[str, str]:
    return {
        **os.environ,
        **service_env(pg_dsn, jwks_url),
        "WEB_STACK": stack,
        "PYTHONPATH": "app",
        "BROKER_URL": broker_url(broker),
    }


@contextmanager
def worker_process(env: dict[str, str], log: Path) -> Iterator[subprocess.Popen[str]]:
    """The worker, as its container runs it. Its output goes to `log`, not a pipe nobody
    reads, which would stall it once full. Ended with its pool child: it runs in a process
    group of its own."""
    command = worker_command()
    command[0] = sys.executable
    with log.open("w") as output:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=BACKEND_ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        try:
            yield process
        finally:
            stop(process)


def stop(process: subprocess.Popen[str], sig: int = signal.SIGTERM) -> None:
    if process.poll() is not None:
        return
    os.killpg(process.pid, sig)
    try:
        process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


UPLOAD_OWNER = "user-worker"
"""The owner `accept_upload` uploads as — the owner the document's lock is keyed by."""


def accept_upload(pg_dsn: str, broker: RabbitMqContainer, content: bytes) -> str:
    """An upload accepted as a request accepts it — its document, its file and its task in
    one transaction, published to the real broker — on the SQLAlchemy stack's storage."""
    engine = build_engine(pg_dsn)
    app = build_publisher_app(broker_url(broker))
    try:
        from holahost_sqlalchemy import SqlAlchemyUnitOfWork

        uow = SqlAlchemyUnitOfWork(engine)
        view = CreateDocumentUseCase(
            documents_repo=SqlAlchemyDocumentsRepo(uow),
            document_sources=SqlAlchemyDocumentSources(uow),
            indexing_queue=CeleryIndexingQueue(app, request_id="req-worker"),
            owner_scope=SqlAlchemyOwnerScope(uow),
            uow=uow,
        ).execute(
            CreateDocumentCmd(
                owner=UPLOAD_OWNER, name="Guidebook", content=content, mime_type="text/plain"
            )
        )
        return view.document_id
    finally:
        app.close()
        engine.dispose()


def document_row(superuser_dsn: str, document_id: str) -> dict[str, Any] | None:
    engine = create_engine(superuser_dsn)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT status, attempts, chunk_count FROM documents WHERE id = :id"),
                {"id": document_id},
            ).one_or_none()
            return None if row is None else dict(row._mapping)
    finally:
        engine.dispose()


def wait_for(
    probe: Callable[[], Any], until: Callable[[Any], bool], *, timeout: float, what: str, log: Path
) -> Any:
    deadline = time.monotonic() + timeout
    seen = None
    while time.monotonic() < deadline:
        seen = probe()
        if until(seen):
            return seen
        time.sleep(0.05)
    pytest.fail(
        f"{what} within {timeout:.0f}s; last seen {seen!r}\n--- worker log ---\n{log.read_text()}"
    )


def queued_messages(broker: RabbitMqContainer) -> int:
    code, output = broker.exec(["rabbitmqctl", "--quiet", "list_queues", "name", "messages"])
    assert code == 0, output
    for line in output.decode().splitlines():
        name, _, count = line.partition("\t")
        if name == QUEUE_NAME:
            return int(count)
    return 0


def purge(broker: RabbitMqContainer) -> None:
    broker.exec(["rabbitmqctl", "--quiet", "purge_queue", QUEUE_NAME])
