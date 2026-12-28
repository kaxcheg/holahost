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

    def test_a_conflict_is_passed_through_at_once(self) -> None:
        # Not retried in the request, for the reason `test_replace_document.py` gives.
        existing = make_document(owner="user-123")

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

        with pytest.raises(ConcurrentUpdateError):
            _uc(documents_repo).execute(
                DeleteDocumentCmd(document_id=str(existing.id), owner="user-123")
            )

        assert documents_repo.locked_gets == 1
        assert documents_repo.deleted == []
