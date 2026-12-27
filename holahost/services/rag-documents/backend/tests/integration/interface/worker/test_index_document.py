"""The indexing task on a real Postgres, without a broker — the race the document's lock
exists for.

A request publishes its task before it commits (spec A-18), so a worker can take the task
while the document is still being created and nothing of it is visible. The worker's first
read takes the document's lock by its identifier, and the request holds that lock from
`add()` until it ends (`DocumentsRepo`, the `_hold` of each stack's repository). So the read
waits, and what it then reads is final: the document, or — the request rolled back — none.

Here a request is held open inside its publish, exactly where production can be caught,
while the task runs against it. Every pair of stacks: an upload one stack's application
accepted is indexed by whichever stack's worker picks it up.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from tests._support.builders import make_embedding
from tests._support.db import await_blocked_advisory_lock
from tests._support.fakes import FakeEmbeddingModel, FakeFileParser, FakeTextChunker
from tests._support.worker import Stack, completion_events, run_storage

from application.dto.documents import CreateDocumentCmd
from application.exceptions import IndexingUnavailableError
from application.ports.ingestion import TextFragment
from application.use_cases.create_document import CreateDocumentUseCase
from config.logging import configure_logging
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber
from infrastructure.db.sqlalchemy.engine import build_engine
from interface.worker.index_document import index_document

pytestmark = pytest.mark.integration

_PAIRS = [
    ("fastapi", "fastapi"),
    ("django", "django"),
    ("fastapi", "django"),
    ("django", "fastapi"),
]
_TEXT = [TextFragment(text="Check-in is at 15:00. " * 12, page=PageNumber(1))]


class _HeldPublisher:
    """Holds the request inside its publish — after its writes, before its commit — until
    the test lets it go, and then confirms the task or refuses it."""

    def __init__(self) -> None:
        self.published = threading.Event()
        self.released = threading.Event()
        self.refuse = False
        self.document_id: DocumentId | None = None

    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None:
        self.document_id = document_id
        self.published.set()
        if not self.released.wait(timeout=10):
            raise RuntimeError("the test never let the publish go")
        if self.refuse:
            raise IndexingUnavailableError


@pytest.fixture
def engine(pg_dsn: str, django_app: Any) -> Iterator[Engine]:
    # `django_app`: Django set up for this process, for the pairs that run its adapters.
    del django_app
    configure_logging()
    built = build_engine(pg_dsn)
    try:
        yield built
    finally:
        built.dispose()


def _in_thread(stack: Stack, work: Any, errors: list[BaseException]) -> threading.Thread:
    def run() -> None:
        try:
            work()
        except BaseException as error:  # handed to the test, which asserts on it
            errors.append(error)
        finally:
            if stack == "django":
                # A thread of its own has a Django connection of its own to give back.
                from django.db import connection

                connection.close()

    return threading.Thread(target=run)


def _race(
    engine: Engine, pg_dsn: str, accepted_by: Stack, indexed_by: Stack, *, refuse: bool
) -> tuple[bool, DocumentId, list[BaseException]]:
    """A request accepts an upload on `accepted_by` and is held in its publish; the task is
    run on `indexed_by` meanwhile; then the request is let go — to commit, or to roll back.

    Returns whether the task waited for the request, the document's id, and what either
    side raised.
    """
    publisher = _HeldPublisher()
    errors: list[BaseException] = []

    def accept() -> None:
        storage = run_storage(accepted_by, engine)
        CreateDocumentUseCase(
            documents_repo=storage.documents_repo,
            document_sources=storage.document_sources,
            indexing_queue=publisher,
            owner_scope=storage.owner_scope,
            uow=storage.uow,
        ).execute(
            CreateDocumentCmd(
                owner="user-1", name="Guidebook", content=b"text", mime_type="text/plain"
            )
        )

    def index() -> None:
        assert publisher.document_id is not None
        index_document(
            document_id=str(publisher.document_id),
            version=1,
            owner="user-1",
            request_id="req-1",
            accepted_at=None,
            redriven=False,
            storage=run_storage(indexed_by, engine),
            parser=FakeFileParser(_TEXT),
            chunker=FakeTextChunker(),
            embedder=FakeEmbeddingModel(make_embedding()),
        )

    request = _in_thread(accepted_by, accept, errors)
    task = _in_thread(indexed_by, index, errors)
    request.start()
    try:
        assert publisher.published.wait(timeout=10), "the request never published"
        task.start()
        # As Postgres itself reports it, not as a sleep suggests.
        waited = await_blocked_advisory_lock(pg_dsn)
        publisher.refuse = refuse
    finally:
        # Let go on every path: a request left open holds `documents` against the suite's
        # `TRUNCATE`, which waits without a timeout.
        publisher.released.set()
        request.join(timeout=10)
        if task.ident is not None:
            task.join(timeout=10)

    assert not request.is_alive() and not task.is_alive()
    assert publisher.document_id is not None
    return waited, publisher.document_id, errors


def _stored(superuser_dsn: str, document_id: DocumentId) -> tuple[str, int] | None:
    engine = create_engine(superuser_dsn)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT status, chunk_count FROM documents WHERE id = :id"),
                {"id": str(document_id)},
            ).one_or_none()
            return None if row is None else (row.status, row.chunk_count)
    finally:
        engine.dispose()


@pytest.mark.parametrize(("accepted_by", "indexed_by"), _PAIRS)
class TestATaskTakenBeforeItsRequestCommitted:
    def test_waits_for_the_request_and_indexes_what_it_committed(
        self,
        engine: Engine,
        pg_dsn: str,
        superuser_dsn: str,
        accepted_by: Stack,
        indexed_by: Stack,
    ) -> None:
        with completion_events() as events:
            waited, document_id, errors = _race(
                engine, pg_dsn, accepted_by, indexed_by, refuse=False
            )

        assert errors == []
        assert waited, "the task did not wait for the request that queued it"
        assert [event["outcome"] for event in events] == ["success"]
        assert _stored(superuser_dsn, document_id) == ("indexed", 1)

    def test_whose_request_rolled_back_is_skipped(
        self,
        engine: Engine,
        pg_dsn: str,
        superuser_dsn: str,
        accepted_by: Stack,
        indexed_by: Stack,
    ) -> None:
        with completion_events() as events:
            waited, document_id, errors = _race(
                engine, pg_dsn, accepted_by, indexed_by, refuse=True
            )

        # The request's own refusal, and nothing from the task: "no document" is an
        # answer, not an error and not a "not yet".
        assert [type(error) for error in errors] == [IndexingUnavailableError]
        assert waited
        assert [event["outcome"] for event in events] == ["skipped"]
        assert _stored(superuser_dsn, document_id) is None
