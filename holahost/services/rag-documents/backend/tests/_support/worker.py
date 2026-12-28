"""The worker's side, for tests that run a task without a broker.

`run_storage(stack, ...)` composes one run's storage as that stack's worker entry point does
(`scripts/worker_fastapi.py`, `scripts/worker_django.py`) — repeated here rather than
imported: importing an entry point bootstraps a worker. `DrainedQueue` is the queue double
the end-to-end suites run on: it holds what an application published and runs it, with the
worker's own task function, when the test drains it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from holahost_http import Scope, request_state
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import Engine

from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope
from interface.singletons import get_chunker, get_embedding_model, get_parser
from interface.worker.index_document import RunStorage, index_document

Stack = Literal["fastapi", "django"]


def run_storage(stack: Stack, engine: Engine | None = None) -> RunStorage:
    """One run's storage on `stack`: SQLAlchemy's needs the engine, Django's needs Django
    set up (the `django_app` fixture) — and, off the main thread, its connection closed
    when the thread is done."""
    if stack == "fastapi":
        assert engine is not None, "the SQLAlchemy stack's storage runs on an engine"
        uow = SqlAlchemyUnitOfWork(engine)
        return RunStorage(
            uow=uow,
            owner_scope=SqlAlchemyOwnerScope(uow),
            documents_repo=SqlAlchemyDocumentsRepo(uow),
            document_sources=SqlAlchemyDocumentSources(uow),
        )
    from holahost_django import DjangoUnitOfWork

    from infrastructure.db.django.document_sources import DjangoDocumentSources
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    django_uow = DjangoUnitOfWork()
    return RunStorage(
        uow=django_uow,
        owner_scope=DjangoOwnerScope(django_uow),
        documents_repo=DjangoDocumentsRepo(),
        document_sources=DjangoDocumentSources(),
    )


@dataclass(frozen=True)
class QueuedTask:
    document_id: str
    version: int
    owner: str
    request_id: str | None
    accepted_at: float


class _Publisher:
    def __init__(self, queue: DrainedQueue, request_id: str | None) -> None:
        self._queue = queue
        self._request_id = request_id

    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None:
        self._queue.tasks.append(
            QueuedTask(str(document_id), version, owner.value, self._request_id, time.time())
        )


class DrainedQueue:
    """Holds each task an application published, until the test drains it."""

    def __init__(self, storage: Callable[[], RunStorage]) -> None:
        self._storage = storage
        self.tasks: list[QueuedTask] = []

    def for_request(self, scope: Scope) -> _Publisher:
        """What a stack's `get_indexing_queue` is replaced with."""
        return _Publisher(self, request_state(scope).get("request_id"))

    def drain(self, storage: Callable[[], RunStorage] | None = None) -> None:
        """Run every queued task, in order, as a worker would — by default on the storage
        of the stack that accepted them; `storage` runs them on another's."""
        build = storage or self._storage
        while self.tasks:
            task = self.tasks.pop(0)
            index_document(
                document_id=task.document_id,
                version=task.version,
                owner=task.owner,
                request_id=task.request_id,
                accepted_at=task.accepted_at,
                redriven=False,
                storage=build(),
                parser=get_parser(),
                chunker=get_chunker(),
                embedder=get_embedding_model(),
            )


@contextmanager
def completion_events() -> Iterator[list[dict[str, Any]]]:
    """Every `op_completed` record written meanwhile, read off the `holahost` logger.

    Not off stdout: the logger does not propagate, and its handler holds the stream it found
    when logging was configured, out of reach of pytest's capture fixtures.
    """
    records: list[dict[str, Any]] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if getattr(record, "event", None) == "op_completed":
                records.append(dict(record.__dict__))

    logger = logging.getLogger("holahost")
    handler = _Collector()
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
