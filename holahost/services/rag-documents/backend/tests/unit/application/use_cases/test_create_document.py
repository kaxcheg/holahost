"""Tests for CreateDocumentUseCase — accepting an upload, not indexing it."""

from __future__ import annotations

import pytest
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeIndexingQueue,
    FakeOwnerScope,
    FakeUnitOfWork,
)

from application.dto.documents import CreateDocumentCmd
from application.exceptions import (
    IndexingUnavailableError,
    InvalidPayloadError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from application.limits import MAX_UPLOAD_SIZE
from application.ports.exceptions import IntegrityError
from application.ports.sources import SourceFile
from application.use_cases.create_document import CreateDocumentUseCase
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

_CMD = CreateDocumentCmd(
    owner="user-123", name="Guidebook.pdf", content=b"pdf-bytes", mime_type="application/pdf"
)


def _uc(
    *,
    documents_repo: FakeDocumentsRepo | None = None,
    document_sources: FakeDocumentSources | None = None,
    indexing_queue: FakeIndexingQueue | None = None,
    uow: FakeUnitOfWork | None = None,
) -> CreateDocumentUseCase:
    return CreateDocumentUseCase(
        documents_repo=documents_repo or FakeDocumentsRepo(),
        document_sources=document_sources or FakeDocumentSources(),
        indexing_queue=indexing_queue or FakeIndexingQueue(),
        owner_scope=FakeOwnerScope(),
        uow=uow or FakeUnitOfWork(),
    )


class _RefusingSources(FakeDocumentSources):
    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None:
        raise IntegrityError


class TestAnUploadIsAccepted:
    def test_the_document_is_stored_pending_with_nothing_to_serve(self) -> None:
        documents_repo = FakeDocumentsRepo()

        view = _uc(documents_repo=documents_repo).execute(_CMD)

        (added,) = documents_repo.added
        assert added.status is DocumentStatus.PENDING
        assert added.version == 1
        assert added.chunks is None
        assert view.status == "pending"
        assert view.failure is None
        assert view.chunk_count == 0
        assert view.name == "Guidebook.pdf"
        assert view.mime_type == "application/pdf"
        # Accepting an upload is not one of the two events `updated_at` records.
        assert view.updated_at == view.created_at

    def test_its_file_and_its_task_go_in_the_document_s_one_transaction(self) -> None:
        documents_repo = FakeDocumentsRepo()
        document_sources = FakeDocumentSources()
        indexing_queue = FakeIndexingQueue()
        uow = FakeUnitOfWork()

        _uc(
            documents_repo=documents_repo,
            document_sources=document_sources,
            indexing_queue=indexing_queue,
            uow=uow,
        ).execute(_CMD)

        document_id = documents_repo.added[0].id
        assert document_sources.files == {
            (document_id, 1): SourceFile(MimeType("application/pdf"), b"pdf-bytes")
        }
        assert indexing_queue.tasks == [(document_id, 1, OwnerSubject("user-123"))]
        assert (uow.commits, uow.rollbacks) == (1, 0)

    def test_the_content_is_not_opened_here(self) -> None:
        # Not a PDF at all: whether the file can be parsed is the worker's to find out.
        cmd = CreateDocumentCmd(
            owner="user-123", name="n", content=b"\x00garbage", mime_type="application/pdf"
        )

        view = _uc().execute(cmd)

        assert view.status == "pending"


class TestAQueueThatDoesNotTakeTheTask:
    def test_rolls_the_upload_back_and_is_let_through(self) -> None:
        uow = FakeUnitOfWork()

        with pytest.raises(IndexingUnavailableError):
            _uc(indexing_queue=FakeIndexingQueue(unavailable=True), uow=uow).execute(_CMD)

        assert (uow.commits, uow.rollbacks) == (0, 1)

    def test_the_task_is_published_after_the_writes(self) -> None:
        # So a task is never published for writes that then fail on their own.
        indexing_queue = FakeIndexingQueue()

        with pytest.raises(IntegrityError):
            _uc(document_sources=_RefusingSources(), indexing_queue=indexing_queue).execute(_CMD)

        assert indexing_queue.tasks == []


class TestTheRequestRefusesWhatIsCheapToJudge:
    @pytest.mark.parametrize(
        ("cmd", "error"),
        [
            (
                CreateDocumentCmd(owner="u", name="n", content=b"x", mime_type="image/png"),
                UnsupportedMediaTypeError,
            ),
            (
                CreateDocumentCmd(owner="u", name="   ", content=b"x", mime_type="text/plain"),
                InvalidPayloadError,
            ),
            (
                CreateDocumentCmd(
                    owner="u",
                    name="n",
                    content=b"x" * (MAX_UPLOAD_SIZE + 1),
                    mime_type="application/pdf",
                ),
                UploadTooLargeError,
            ),
        ],
        ids=["mime-type", "name", "size"],
    )
    def test_and_stores_and_queues_nothing(
        self, cmd: CreateDocumentCmd, error: type[Exception]
    ) -> None:
        documents_repo = FakeDocumentsRepo()
        document_sources = FakeDocumentSources()
        indexing_queue = FakeIndexingQueue()

        with pytest.raises(error):
            _uc(
                documents_repo=documents_repo,
                document_sources=document_sources,
                indexing_queue=indexing_queue,
            ).execute(cmd)

        assert documents_repo.added == []
        assert document_sources.files == {}
        assert indexing_queue.tasks == []

    def test_an_empty_name_is_refused_for_the_name(self) -> None:
        cmd = CreateDocumentCmd(owner="u", name="   ", content=b"x", mime_type="application/pdf")

        with pytest.raises(InvalidPayloadError) as exc:
            _uc().execute(cmd)

        assert exc.value.field == "name"
