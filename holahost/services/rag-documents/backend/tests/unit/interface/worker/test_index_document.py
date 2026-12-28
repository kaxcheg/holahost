"""Tests for the indexing task — what a run does once its message is read, with every port
faked: no broker, no database, no model.

The task is to a run what a route is to a request. It records what a run refused on the
upload, turns every outcome into one `op_completed` line, and lets escape only a database
that is away — for Celery to retry the task — after its own line about it: what else
escaped, Celery would log in a format of its own, past the log allowlist.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from tests._support.builders import make_document, make_embedding
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeEmbeddingModel,
    FakeFileParser,
    FakeOwnerScope,
    FakeTextChunker,
    FakeUnitOfWork,
)

from application.exceptions import DocumentParseError
from application.limits import MAX_INDEXING_ATTEMPTS
from application.ports.exceptions import (
    ConcurrentUpdateError,
    EmbeddingFailedError,
    IntegrityError,
    StorageUnavailableError,
)
from application.ports.ingestion import TextFragment
from application.ports.sources import SourceFile
from config.logging import configure_logging
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.embedding import Embedding
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber
from interface.worker.index_document import RunStorage, index_document

_OWNER = OwnerSubject("user-123")
_TEXT = [TextFragment(text="x" * 250, page=PageNumber(1))]


def _pending(*, attempts: int = 0) -> Document:
    return make_document(chunk_count=0, status=DocumentStatus.PENDING, attempts=attempts)


def _storage(*documents: Document, repo: FakeDocumentsRepo | None = None) -> RunStorage:
    sources = FakeDocumentSources()
    for document in documents:
        sources.seed(
            document.id, document.version, SourceFile(MimeType("text/plain"), b"x"), owner=_OWNER
        )
    return RunStorage(
        uow=FakeUnitOfWork(),
        owner_scope=FakeOwnerScope(),
        documents_repo=repo or FakeDocumentsRepo(list(documents)),
        document_sources=sources,
    )


def _run(
    document: Document,
    storage: RunStorage,
    *,
    parser: FakeFileParser | None = None,
    embedder: FakeEmbeddingModel | None = None,
    accepted_at: float | None = None,
    redriven: bool = False,
) -> None:
    # In the test's body, not a fixture: the handler binds the stream it finds, and only
    # here is that the stream `capsys` reads.
    configure_logging()
    index_document(
        document_id=str(document.id),
        version=document.version,
        owner="user-123",
        request_id="req-1",
        accepted_at=accepted_at,
        redriven=redriven,
        storage=storage,
        parser=parser or FakeFileParser(_TEXT),
        chunker=FakeTextChunker(),
        embedder=embedder or FakeEmbeddingModel(make_embedding()),
    )


def _line(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    lines = [json.loads(raw) for raw in capsys.readouterr().out.strip().splitlines()]
    (line,) = [line for line in lines if line.get("event") == "op_completed"]
    found: dict[str, Any] = line
    return found


def _stored(storage: RunStorage, document: Document) -> Document:
    with FakeUnitOfWork():
        FakeOwnerScope().bind(_OWNER)
        stored = storage.documents_repo.get(document.id)
    assert stored is not None
    return stored


class TestARunThatIndexes:
    def test_writes_one_line_of_what_became_of_the_upload(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        _run(document, _storage(document))

        line = _line(capsys)
        assert line["route"] == "TASK index_document"
        assert line["outcome"] == "success"
        assert line["level"] == "INFO"
        # The request that queued it and the owner, so one identifier finds both lines;
        # the client is the accepting line's to tell.
        assert line["request_id"] == "req-1"
        assert line["sub"] == "user-123"
        assert line.get("client_id") is None
        assert line["document_id"] == str(document.id)
        assert (line["version"], line["attempt"], line["chunk_count"]) == (1, 1, 1)

    def test_times_its_stages(self, capsys: pytest.CaptureFixture[str]) -> None:
        document = _pending()

        _run(document, _storage(document))

        line = _line(capsys)
        assert set(line["stage_ms"]) == {"parse", "chunk", "embed", "persist"}
        assert all(ms >= 0 for ms in line["stage_ms"].values())
        assert sum(line["stage_ms"].values()) <= line["duration_ms"] + 1.0

    def test_tells_how_long_its_upload_took_to_become_searchable(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # From the upload's acceptance, which the message carries, to this line: the wait in
        # the queue and every earlier run included, which `duration_ms` — this run — is not.
        document = _pending()

        before = time.time()
        _run(document, _storage(document), accepted_at=before - 5)
        after = time.time()

        line = _line(capsys)
        assert 5000 <= line["since_accepted_ms"] <= (after - before + 5) * 1000
        assert line["since_accepted_ms"] > line["duration_ms"]

    def test_without_the_acceptance_time_tells_none(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        _run(document, _storage(document), accepted_at=None)

        assert _line(capsys)["since_accepted_ms"] is None

    @pytest.mark.parametrize("redriven", [False, True])
    def test_tells_whether_its_task_was_moved_back_from_the_dead_letter_queue(
        self, redriven: bool, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # An upload whose task was dead-lettered was counted then; its run after the move
        # back is told apart, so that it is not counted again.
        document = _pending()

        _run(document, _storage(document), redriven=redriven)

        assert _line(capsys)["redriven"] is redriven


class TestARunWithNothingToDo:
    def test_is_skipped(self, capsys: pytest.CaptureFixture[str]) -> None:
        document = _pending()

        _run(document, _storage(repo=FakeDocumentsRepo()))

        line = _line(capsys)
        assert (line["outcome"], line["level"]) == ("skipped", "INFO")


class TestARunThatEndsTheUploadFailed:
    def test_for_a_reason_that_is_the_file_s_records_it_and_warns(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()
        storage = _storage(document)

        _run(document, storage, parser=FakeFileParser(error=DocumentParseError()))

        stored = _stored(storage, document)
        assert stored.status is DocumentStatus.FAILED
        assert stored.failure is not None and stored.failure.code == "DocumentParseError"
        assert storage.document_sources.versions(document.id) == []  # type: ignore[attr-defined]
        line = _line(capsys)
        assert (line["outcome"], line["level"], line["attempt"]) == (
            "DocumentParseError",
            "WARNING",
            1,
        )

    def test_for_a_reason_that_is_the_service_s_records_it_as_an_error(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending(attempts=MAX_INDEXING_ATTEMPTS)
        storage = _storage(document)

        _run(document, storage)

        stored = _stored(storage, document)
        assert stored.failure is not None
        assert (stored.failure.code, stored.failure.details) == (
            "IndexingAttemptsExhaustedError",
            {"attempts": MAX_INDEXING_ATTEMPTS},
        )
        line = _line(capsys)
        assert (line["outcome"], line["level"]) == ("IndexingAttemptsExhaustedError", "ERROR")

    def test_a_refusal_that_arrives_after_a_newer_upload_records_nothing(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Without the check on the failure path a first upload failing late would mark the
        # newer upload `failed` and delete its file.
        document = _pending()
        storage = _storage(document)
        repo = storage.documents_repo

        class _ReplacedWhileParsing(FakeFileParser):
            def parse(self, content: bytes, mime_type: MimeType) -> list[TextFragment]:
                with FakeUnitOfWork():
                    FakeOwnerScope().bind(_OWNER)
                    newer = repo.get(document.id, lock=True)
                    assert newer is not None
                    newer.submit()
                    repo.update(newer)
                raise DocumentParseError

        _run(document, storage, parser=_ReplacedWhileParsing())

        stored = _stored(storage, document)
        assert (stored.version, stored.status, stored.failure) == (2, DocumentStatus.PENDING, None)
        assert _line(capsys)["outcome"] == "skipped"


@pytest.mark.parametrize("away", [StorageUnavailableError, ConcurrentUpdateError])
class TestADatabaseThatIsAway:
    """Escapes, for Celery to retry the task whole — after the task's own line about it,
    since Celery's line about the retry is not let through."""

    def test_at_the_start_escapes_after_its_line(
        self, away: type[Exception], capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        class _Away(FakeDocumentsRepo):
            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                raise away("the database is away")

        with pytest.raises(away):
            _run(document, _storage(document, repo=_Away([document])))

        line = _line(capsys)
        assert (line["outcome"], line["level"]) == (away.__name__, "WARNING")
        assert line["request_id"] == "req-1"

    def test_while_recording_a_refusal_escapes(
        self, away: type[Exception], capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        class _AwayForTheFailure(FakeDocumentsRepo):
            def update(self, document: Document) -> None:
                if document.status is DocumentStatus.FAILED:
                    raise away
                super().update(document)

        with pytest.raises(away):
            _run(
                document,
                _storage(document, repo=_AwayForTheFailure([document])),
                parser=FakeFileParser(error=DocumentParseError()),
            )

        assert _line(capsys)["outcome"] == away.__name__

    def test_while_recording_what_nobody_foresaw_escapes(
        self, away: type[Exception], capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        class _AwayForTheFailure(FakeDocumentsRepo):
            def update(self, document: Document) -> None:
                if document.status is DocumentStatus.FAILED:
                    raise away
                super().update(document)

        with pytest.raises(away):
            _run(
                document,
                _storage(document, repo=_AwayForTheFailure([document])),
                embedder=_BrokenEmbedder(make_embedding()),
            )

        assert _line(capsys)["outcome"] == away.__name__


class _BrokenEmbedder(FakeEmbeddingModel):
    def embed_texts(self, texts: list[str]) -> list[Embedding]:
        raise EmbeddingFailedError("onnxruntime: bad alloc")


class TestWhatNobodyForesaw:
    def test_is_recorded_as_internal_and_does_not_escape(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()
        storage = _storage(document)

        _run(document, storage, embedder=_BrokenEmbedder(make_embedding()))

        stored = _stored(storage, document)
        assert stored.status is DocumentStatus.FAILED
        assert stored.failure is not None and stored.failure.code == "InternalError"
        line = _line(capsys)
        assert (line["outcome"], line["level"], line["attempt"]) == ("InternalError", "ERROR", 1)
        # The reason goes to the log alone: the failure the owner reads carries none.
        assert "EmbeddingFailedError" in line["error_reason"]
        assert stored.failure.details == {}

    def test_in_a_run_a_newer_upload_superseded_ends_no_upload_and_is_still_an_error(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The newer upload is not failed for the older one's run — its own task indexes it —
        # so the line says what became of this upload: nothing. The defect is still the
        # service's, at `ERROR` with its reason; it is not counted as an upload that failed.
        document = _pending()
        storage = _storage(document)
        repo = storage.documents_repo

        class _ReplacedThenBroken(FakeEmbeddingModel):
            def embed_texts(self, texts: list[str]) -> list[Embedding]:
                with FakeUnitOfWork():
                    FakeOwnerScope().bind(_OWNER)
                    newer = repo.get(document.id, lock=True)
                    assert newer is not None
                    newer.submit()
                    repo.update(newer)
                raise EmbeddingFailedError("onnxruntime: bad alloc")

        _run(document, storage, embedder=_ReplacedThenBroken(make_embedding()))

        stored = _stored(storage, document)
        assert (stored.version, stored.status, stored.failure) == (2, DocumentStatus.PENDING, None)
        line = _line(capsys)
        assert (line["outcome"], line["level"]) == ("skipped", "ERROR")
        assert "EmbeddingFailedError" in line["error_reason"]

    def test_a_failure_that_cannot_be_recorded_still_does_not_escape(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        document = _pending()

        class _CannotWrite(FakeDocumentsRepo):
            def update(self, document: Document) -> None:
                if document.status is DocumentStatus.FAILED:
                    raise IntegrityError
                super().update(document)

        _run(
            document,
            _storage(document, repo=_CannotWrite([document])),
            embedder=_BrokenEmbedder(make_embedding()),
        )

        line = _line(capsys)
        assert (line["outcome"], line["level"]) == ("InternalError", "ERROR")
