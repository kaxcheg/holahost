"""The suite's database refuses a write its document's lock does not cover
(`tests/_support/lock_invariant.py`). These tests show the check itself; every other test
that writes — on either stack, in a request or in the worker — passes through it.
"""

from __future__ import annotations

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from tests._support.builders import make_document_with_chunks
from tests._support.db import AsOwner

from application.ports.exceptions import IntegrityError
from application.ports.sources import SourceFile
from domain.value_objects.document_name import DocumentName
from domain.value_objects.mime_type import MimeType
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo

pytestmark = pytest.mark.integration

_FILE = SourceFile(MimeType("text/plain"), b"bytes")


@pytest.fixture
def repo(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentsRepo:
    return SqlAlchemyDocumentsRepo(uow)


@pytest.fixture
def sources(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentSources:
    return SqlAlchemyDocumentSources(uow)


class TestAWriteWithoutTheDocumentSLock:
    def test_of_the_document_is_refused(
        self, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
    ) -> None:
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        with pytest.raises(IntegrityError), as_owner("user-1"):
            read = repo.get(document.id)  # no lock
            assert read is not None
            read.submit(DocumentName("Renamed.pdf"))
            repo.update(read)

    def test_of_its_files_is_refused(
        self,
        repo: SqlAlchemyDocumentsRepo,
        sources: SqlAlchemyDocumentSources,
        as_owner: AsOwner,
    ) -> None:
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        with pytest.raises(IntegrityError), as_owner("user-1"):
            sources.put(document.id, 2, _FILE)


class TestAWriteUnderTheDocumentSLock:
    def test_goes_through(
        self,
        repo: SqlAlchemyDocumentsRepo,
        sources: SqlAlchemyDocumentSources,
        as_owner: AsOwner,
    ) -> None:
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)
            sources.put(document.id, 1, _FILE)

        with as_owner("user-1"):
            held = repo.get(document.id, lock=True)
            assert held is not None
            held.submit(DocumentName("Renamed.pdf"))
            repo.update(held)
            sources.delete(document.id, 1)
            repo.delete(document.id)
