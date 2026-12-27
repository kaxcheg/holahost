"""Tests for FailIndexingUseCase — the one way an upload ends `failed`: a refusal the run
raised, or `InternalError` for what nobody foresaw."""

from __future__ import annotations

import pytest
from tests._support.builders import make_document
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeOwnerScope,
    FakeUnitOfWork,
)

from application.dto.documents import FailureView, JsonScalar
from application.dto.indexing import FailIndexingCmd, IndexingOutcome, IndexingResult
from application.ports.exceptions import ConcurrentUpdateError, StorageUnavailableError
from application.ports.sources import SourceFile
from application.use_cases.fail_indexing import FailIndexingUseCase
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

_OWNER = OwnerSubject("user-123")
_FILE = SourceFile(MimeType("text/plain"), b"bytes")


def _sources_holding(document_id: DocumentId, *versions: int) -> FakeDocumentSources:
    sources = FakeDocumentSources()
    for version in versions:
        sources.seed(document_id, version, _FILE, owner=_OWNER)
    return sources


def _cmd(
    document: Document,
    version: int,
    code: str = "InternalError",
    details: dict[str, JsonScalar] | None = None,
) -> FailIndexingCmd:
    return FailIndexingCmd(
        document_id=str(document.id),
        version=version,
        owner="user-123",
        code=code,
        details=details or {},
    )


def _uc(documents_repo: FakeDocumentsRepo, sources: FakeDocumentSources) -> FailIndexingUseCase:
    return FailIndexingUseCase(
        documents_repo=documents_repo,
        document_sources=sources,
        owner_scope=FakeOwnerScope(),
        uow=FakeUnitOfWork(),
    )


def _stored(documents_repo: FakeDocumentsRepo, document: Document) -> Document:
    with FakeUnitOfWork():
        FakeOwnerScope().bind(_OWNER)
        stored = documents_repo.get(document.id)
    assert stored is not None
    return stored


class TestFailIndexingUseCase:
    def test_ends_the_current_upload_failed_and_deletes_its_file(self) -> None:
        document = make_document(
            chunk_count=2, status=DocumentStatus.PENDING, version=2, attempts=1
        )
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, 1, 2)

        result = _uc(documents_repo, sources).execute(
            _cmd(document, 2, "EmptyDocumentError", {"min_chars": 200})
        )

        assert result == IndexingResult(
            IndexingOutcome.FAILED,
            attempt=1,
            failure=FailureView("EmptyDocumentError", {"min_chars": 200}),
        )
        stored = _stored(documents_repo, document)
        assert stored.status is DocumentStatus.FAILED
        assert stored.failure == IndexingFailure("EmptyDocumentError", {"min_chars": 200})
        # What a search serves is untouched; only the failed upload's file is gone.
        assert stored.chunk_count == 2
        assert sources.versions(document.id) == [1]

    def test_records_nothing_for_an_upload_a_newer_one_superseded(self) -> None:
        # Without the check a first upload failing late would mark the newer upload
        # `failed` and delete its file.
        document = make_document(chunk_count=0, status=DocumentStatus.PENDING, version=2)
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, 2)

        result = _uc(documents_repo, sources).execute(_cmd(document, version=1))

        assert result == IndexingResult(IndexingOutcome.SKIPPED)
        assert documents_repo.updated == []
        assert sources.versions(document.id) == [2]

    def test_records_nothing_for_a_document_that_is_gone(self) -> None:
        document = make_document(status=DocumentStatus.PENDING)

        result = _uc(FakeDocumentsRepo(), FakeDocumentSources()).execute(_cmd(document, version=1))

        assert result == IndexingResult(IndexingOutcome.SKIPPED)

    @pytest.mark.parametrize("away", [StorageUnavailableError, ConcurrentUpdateError])
    def test_a_database_that_is_away_is_passed_through_with_nothing_written(
        self, away: type[Exception]
    ) -> None:
        # Not waited out here: the task is retried whole, by the broker.
        document = make_document(chunk_count=0, status=DocumentStatus.PENDING, version=1)

        class _Away(FakeDocumentsRepo):
            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                raise away

        documents_repo = _Away([document])
        sources = _sources_holding(document.id, 1)

        with pytest.raises(away):
            _uc(documents_repo, sources).execute(_cmd(document, version=1))

        assert documents_repo.updated == []
        assert sources.versions(document.id) == [1]
