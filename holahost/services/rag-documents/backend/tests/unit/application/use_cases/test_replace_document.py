"""Tests for ReplaceDocumentUseCase — opening the next upload, not indexing it."""

from __future__ import annotations

import uuid

import pytest
from tests._support.builders import make_document
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeIndexingQueue,
    FakeOwnerScope,
    FakeUnitOfWork,
)

from application.dto.documents import ReplaceDocumentCmd
from application.exceptions import (
    IndexingUnavailableError,
    InvalidPayloadError,
    NotFoundError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from application.limits import MAX_UPLOAD_SIZE
from application.ports.exceptions import ConcurrentUpdateError
from application.ports.sources import SourceFile
from application.use_cases.replace_document import ReplaceDocumentUseCase
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

_OWNER = OwnerSubject("user-123")
_SERVED_SOURCE = SourceFile(MimeType("text/plain"), b"served")
_PENDING_SOURCE = SourceFile(MimeType("text/plain"), b"pending")
_NEW_SOURCE = SourceFile(MimeType("application/pdf"), b"new-bytes")


def _uc(
    documents_repo: FakeDocumentsRepo,
    *,
    document_sources: FakeDocumentSources | None = None,
    indexing_queue: FakeIndexingQueue | None = None,
    owner_scope: FakeOwnerScope | None = None,
    uow: FakeUnitOfWork | None = None,
) -> ReplaceDocumentUseCase:
    return ReplaceDocumentUseCase(
        documents_repo=documents_repo,
        document_sources=document_sources or FakeDocumentSources(),
        indexing_queue=indexing_queue or FakeIndexingQueue(),
        owner_scope=owner_scope or FakeOwnerScope(),
        uow=uow or FakeUnitOfWork(),
    )


def _cmd(document: Document, **overrides: object) -> ReplaceDocumentCmd:
    values: dict[str, object] = {
        "document_id": str(document.id),
        "owner": "user-123",
        "content": b"new-bytes",
        "mime_type": "application/pdf",
    }
    values.update(overrides)
    return ReplaceDocumentCmd(**values)  # type: ignore[arg-type]


def _sources_holding(
    document_id: DocumentId, *files: tuple[int, SourceFile]
) -> FakeDocumentSources:
    """Stored files as they stand after earlier uploads of ``document_id``."""
    sources = FakeDocumentSources()
    for version, source in files:
        sources.seed(document_id, version, source, owner=_OWNER)
    return sources


class TestTheNextUploadIsOpened:
    def test_keeping_the_id_and_leaving_what_search_serves(self) -> None:
        existing = make_document(chunk_count=3, mime_type="text/plain", version=1)
        documents_repo = FakeDocumentsRepo([existing])

        view = _uc(documents_repo).execute(_cmd(existing))

        (updated,) = documents_repo.updated
        assert updated.version == 2
        assert updated.status is DocumentStatus.PENDING
        assert updated.attempts == 0
        assert updated.chunks is None  # the chunks are not touched
        assert view.document_id == str(existing.id)
        assert view.status == "pending"
        # What a search serves until the new upload is indexed.
        assert view.chunk_count == 3
        assert view.mime_type == "text/plain"
        assert view.updated_at == existing.updated_at

    def test_its_file_is_stored_beside_the_served_one(self) -> None:
        existing = make_document(version=1)
        document_sources = _sources_holding(existing.id, (1, _SERVED_SOURCE))

        _uc(FakeDocumentsRepo([existing]), document_sources=document_sources).execute(
            _cmd(existing)
        )

        assert document_sources.files == {
            (existing.id, 1): _SERVED_SOURCE,
            (existing.id, 2): _NEW_SOURCE,
        }

    def test_its_task_is_queued_in_the_same_transaction(self) -> None:
        existing = make_document(version=1)
        indexing_queue = FakeIndexingQueue()
        uow = FakeUnitOfWork()

        _uc(FakeDocumentsRepo([existing]), indexing_queue=indexing_queue, uow=uow).execute(
            _cmd(existing)
        )

        assert indexing_queue.tasks == [(existing.id, 2, _OWNER)]
        assert (uow.commits, uow.rollbacks) == (1, 0)

    def test_it_supersedes_an_upload_still_pending_and_deletes_that_one_s_file(self) -> None:
        existing = make_document(chunk_count=1, status=DocumentStatus.PENDING, version=2)
        document_sources = _sources_holding(existing.id, (1, _SERVED_SOURCE), (2, _PENDING_SOURCE))

        _uc(FakeDocumentsRepo([existing]), document_sources=document_sources).execute(
            _cmd(existing)
        )

        assert document_sources.files == {
            (existing.id, 1): _SERVED_SOURCE,
            (existing.id, 3): _NEW_SOURCE,
        }

    def test_after_a_failed_upload_the_failure_is_cleared(self) -> None:
        existing = make_document(
            chunk_count=1,
            status=DocumentStatus.FAILED,
            failure=IndexingFailure("DocumentParseError"),
            version=2,
        )
        documents_repo = FakeDocumentsRepo([existing])

        view = _uc(documents_repo).execute(_cmd(existing))

        assert view.status == "pending"
        assert view.failure is None
        assert documents_repo.updated[0].version == 3

    def test_a_name_passed_renames_at_once(self) -> None:
        existing = make_document(name="Original.pdf")

        view = _uc(FakeDocumentsRepo([existing])).execute(_cmd(existing, name="Renamed.pdf"))

        assert view.name == "Renamed.pdf"
        assert view.updated_at >= existing.updated_at

    def test_no_name_keeps_the_current_one(self) -> None:
        existing = make_document(name="Original.pdf")

        view = _uc(FakeDocumentsRepo([existing])).execute(_cmd(existing, name=None))

        assert view.name == "Original.pdf"


class TestAQueueThatDoesNotTakeTheTask:
    def test_rolls_the_upload_back_and_is_let_through(self) -> None:
        existing = make_document()
        uow = FakeUnitOfWork()

        with pytest.raises(IndexingUnavailableError):
            _uc(
                FakeDocumentsRepo([existing]),
                indexing_queue=FakeIndexingQueue(unavailable=True),
                uow=uow,
            ).execute(_cmd(existing))

        assert (uow.commits, uow.rollbacks) == (0, 1)


class TestTheRequestRefusesWhatIsCheapToJudge:
    """Before any transaction: an upload the request refuses must not take the document's
    lock."""

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"mime_type": "image/png"}, UnsupportedMediaTypeError),
            ({"name": "   "}, InvalidPayloadError),
            ({"content": b"x" * (MAX_UPLOAD_SIZE + 1)}, UploadTooLargeError),
        ],
        ids=["mime-type", "name", "size"],
    )
    def test_and_touches_nothing(
        self, overrides: dict[str, object], error: type[Exception]
    ) -> None:
        existing = make_document(version=1)
        documents_repo = FakeDocumentsRepo([existing])
        document_sources = _sources_holding(existing.id, (1, _SERVED_SOURCE))
        indexing_queue = FakeIndexingQueue()
        owner_scope = FakeOwnerScope()

        with pytest.raises(error):
            _uc(
                documents_repo,
                document_sources=document_sources,
                indexing_queue=indexing_queue,
                owner_scope=owner_scope,
            ).execute(_cmd(existing, **overrides))

        assert owner_scope.bound == []  # no transaction was opened
        assert documents_repo.updated == []
        assert document_sources.files == {(existing.id, 1): _SERVED_SOURCE}
        assert indexing_queue.tasks == []

    def test_an_empty_name_is_refused_for_the_name(self) -> None:
        existing = make_document()

        with pytest.raises(InvalidPayloadError) as exc:
            _uc(FakeDocumentsRepo([existing])).execute(_cmd(existing, name="   "))

        assert exc.value.field == "name"


class TestAnotherOwnersOrAMissingDocument:
    def test_a_missing_one_is_not_found(self) -> None:
        cmd = ReplaceDocumentCmd(
            document_id=str(uuid.uuid4()), owner="user-123", content=b"x", mime_type="text/plain"
        )

        with pytest.raises(NotFoundError):
            _uc(FakeDocumentsRepo()).execute(cmd)

    def test_another_owner_s_is_indistinguishable_from_a_missing_one(self) -> None:
        existing = make_document(owner="someone-else")
        indexing_queue = FakeIndexingQueue()

        with pytest.raises(NotFoundError):
            _uc(FakeDocumentsRepo([existing]), indexing_queue=indexing_queue).execute(
                _cmd(existing)
            )

        assert indexing_queue.tasks == []


class TestAConflict:
    def test_is_passed_through_at_once_with_nothing_published(self) -> None:
        """Not retried in the request: every write of a document takes its one lock first,
        so two of them cannot deadlock, and READ COMMITTED raises no serialization
        failure — what is left is a statement timeout, which a retry would only repeat.
        The client repeats the request."""
        existing = make_document()

        class _Conflicting(FakeDocumentsRepo):
            def __init__(self) -> None:
                super().__init__([existing])
                self.locked_gets = 0

            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                if lock:
                    self.locked_gets += 1
                    raise ConcurrentUpdateError
                return super().get(document_id, lock=lock)

        documents_repo = _Conflicting()
        indexing_queue = FakeIndexingQueue()

        with pytest.raises(ConcurrentUpdateError):
            _uc(documents_repo, indexing_queue=indexing_queue).execute(_cmd(existing))

        assert documents_repo.locked_gets == 1
        assert indexing_queue.tasks == []
