"""Tests for GetDocumentUseCase."""

from __future__ import annotations

import uuid

import pytest
from tests._support.builders import make_document
from tests._support.fakes import FakeDocumentsRepo, FakeOwnerScope, FakeUnitOfWork

from application.dto.documents import GetDocumentCmd
from application.exceptions import NotFoundError
from application.use_cases.get_document import GetDocumentUseCase
from domain.value_objects.owner_subject import OwnerSubject


def _uc(
    documents_repo: FakeDocumentsRepo, owner_scope: FakeOwnerScope | None = None
) -> GetDocumentUseCase:
    return GetDocumentUseCase(
        documents_repo=documents_repo,
        owner_scope=owner_scope or FakeOwnerScope(),
        uow=FakeUnitOfWork(),
    )


class TestGetDocumentUseCase:
    def test_returns_document_view(self) -> None:
        existing = make_document(owner="user-123", name="Guidebook.pdf")
        owner_scope = FakeOwnerScope()
        uc = _uc(FakeDocumentsRepo([existing]), owner_scope)

        view = uc.execute(GetDocumentCmd(document_id=str(existing.id), owner="user-123"))

        assert view.document_id == str(existing.id)
        assert view.name == "Guidebook.pdf"
        # The command's owner, and no other, is whose transaction this was.
        assert owner_scope.bound == [OwnerSubject("user-123")]

    def test_missing_document_raises_not_found(self) -> None:
        uc = _uc(FakeDocumentsRepo())
        with pytest.raises(NotFoundError):
            uc.execute(GetDocumentCmd(document_id=str(uuid.uuid4()), owner="user-123"))

    def test_other_owners_document_raises_not_found(self) -> None:
        existing = make_document(owner="someone-else")
        uc = _uc(FakeDocumentsRepo([existing]))
        with pytest.raises(NotFoundError):
            uc.execute(GetDocumentCmd(document_id=str(existing.id), owner="user-123"))
