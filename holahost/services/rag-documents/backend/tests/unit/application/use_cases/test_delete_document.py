"""Tests for DeleteDocumentUseCase."""

from __future__ import annotations

import uuid

import pytest
from tests._support.builders import make_document
from tests._support.fakes import FakeDocumentsRepo, FakeOwnerScope, FakeUnitOfWork

from application.dto.documents import DeleteDocumentCmd
from application.exceptions import NotFoundError
from application.ports.exceptions import ConcurrentUpdateError
from application.use_cases.delete_document import DeleteDocumentUseCase
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject


def _uc(
    documents_repo: FakeDocumentsRepo, owner_scope: FakeOwnerScope | None = None
) -> DeleteDocumentUseCase:
    return DeleteDocumentUseCase(
        documents_repo=documents_repo,
        owner_scope=owner_scope or FakeOwnerScope(),
        uow=FakeUnitOfWork(),
    )


class TestDeleteDocumentUseCase:
    def test_deletes_document(self) -> None:
        existing = make_document(owner="user-123")
        documents_repo = FakeDocumentsRepo([existing])
        uc = _uc(documents_repo)

        uc.execute(DeleteDocumentCmd(document_id=str(existing.id), owner="user-123"))

        assert documents_repo.deleted == [existing.id]

    def test_missing_document_raises_not_found(self) -> None:
        uc = _uc(FakeDocumentsRepo())
        with pytest.raises(NotFoundError):
            uc.execute(DeleteDocumentCmd(document_id=str(uuid.uuid4()), owner="user-123"))

    def test_repeated_delete_is_idempotent_by_effect(self) -> None:
        existing = make_document(owner="user-123")
        documents_repo = FakeDocumentsRepo([existing])
        uc = _uc(documents_repo)
        cmd = DeleteDocumentCmd(document_id=str(existing.id), owner="user-123")

        uc.execute(cmd)
        with pytest.raises(NotFoundError):
            uc.execute(cmd)

    def test_retries_once_on_concurrent_update_then_succeeds(self) -> None:
        existing = make_document(owner="user-123")

        class _FlakyDocumentsRepo(FakeDocumentsRepo):
            def __init__(self) -> None:
                super().__init__([existing])
                self._locked_gets = 0

            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                if lock:
                    self._locked_gets += 1
                    if self._locked_gets == 1:
                        raise ConcurrentUpdateError
                return super().get(document_id, lock=lock)

        documents_repo = _FlakyDocumentsRepo()
        owner_scope = FakeOwnerScope()
        uc = _uc(documents_repo, owner_scope)
        uc.execute(DeleteDocumentCmd(document_id=str(existing.id), owner="user-123"))
        assert documents_repo.deleted == [existing.id]
        # The retry is a new transaction, and the scope went with the one rolled back: it is
        # bound once per attempt, not once per call.
        assert owner_scope.bound == [OwnerSubject("user-123")] * 2

    def test_gives_up_after_two_retries(self) -> None:
        existing = make_document(owner="user-123")

        class _AlwaysConflictingDocumentsRepo(FakeDocumentsRepo):
            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                if lock:
                    raise ConcurrentUpdateError
                return super().get(document_id, lock=lock)

        documents_repo = _AlwaysConflictingDocumentsRepo([existing])
        uc = _uc(documents_repo)
        with pytest.raises(ConcurrentUpdateError):
            uc.execute(DeleteDocumentCmd(document_id=str(existing.id), owner="user-123"))
