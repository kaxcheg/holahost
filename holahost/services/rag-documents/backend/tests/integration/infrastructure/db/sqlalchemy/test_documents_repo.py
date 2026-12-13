"""`SqlAlchemyDocumentsRepo` against a real Postgres, under the unprivileged role.

The adapter knows no owner: every transaction here is scoped the way a use case scopes its
own (`as_owner`), and what another owner can and cannot reach is then Postgres row-level
security's doing, not the adapter's. The scope itself is `test_owner_scope.py`'s.
"""

from __future__ import annotations

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from tests._support.builders import make_chunk, make_document_with_chunks
from tests._support.db import AsOwner

from application.exceptions import NotFoundError
from application.ports.exceptions import IntegrityError
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy import schema
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo

pytestmark = pytest.mark.integration


@pytest.fixture
def repo(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentsRepo:
    return SqlAlchemyDocumentsRepo(uow)


def _chunk_rows(uow: SqlAlchemyUnitOfWork, document_id: DocumentId) -> list[object]:
    """Reads `chunks` rows directly, bypassing the repo's own SQL. Inside a scoped
    transaction, like any other statement: RLS applies to this raw query too."""
    return list(
        uow.connection()
        .execute(schema.chunks.select().where(schema.chunks.c.document_id == document_id))
        .mappings()
        .all()
    )


def test_add_then_get_roundtrips(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None
    assert fetched.id == document.id
    assert fetched.name.value == document.name.value
    assert fetched.chunk_count == 2
    assert fetched.chunks is None  # a plain read never loads chunk contents back
    with as_owner("user-1"):
        assert len(_chunk_rows(uow, document.id)) == 2


def test_get_by_wrong_owner_returns_none(repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        fetched = repo.get(document.id)
    assert fetched is None


def test_update_rename_only_leaves_chunks_untouched(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", name="Original.pdf", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        assert fetched.chunks is None  # matches ReplaceDocumentUseCase's real pattern
        fetched.rename(DocumentName("Renamed.pdf"))
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.name.value == "Renamed.pdf"
        assert refetched.chunk_count == 2
        assert len(_chunk_rows(uow, document.id)) == 2


def test_update_replaces_chunks_when_given(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    new_chunks = [make_chunk(document_id=document.id, index=i) for i in range(3)]
    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        fetched.replace_content(MimeType("text/plain"), new_chunks)
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.mime_type.value == "text/plain"
        assert refetched.chunk_count == 3
        assert len(_chunk_rows(uow, document.id)) == 3


def test_update_by_wrong_owner_raises_not_found(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """The `WHERE id = ...` matches 0 rows in a transaction scoped to a different owner —
    proving the block is Postgres's, not a pre-check the caller could have skipped."""
    victim_document = make_document_with_chunks(owner="victim", name="Original.pdf")
    with as_owner("victim"):
        repo.add(victim_document)

    forged = Document.from_repo(
        id=victim_document.id,
        owner=OwnerSubject("attacker"),
        name=DocumentName("Hacked.pdf"),
        mime_type=victim_document.mime_type,
        chunk_count=victim_document.chunk_count,
        created_at=victim_document.created_at,
        updated_at=victim_document.updated_at,
    )
    with pytest.raises(NotFoundError), as_owner("attacker"):
        repo.update(forged)

    with as_owner("victim"):
        fetched = repo.get(victim_document.id)
    assert fetched is not None
    assert fetched.name.value == "Original.pdf"


def test_delete_by_wrong_owner_raises_not_found(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with pytest.raises(NotFoundError), as_owner("someone-else"):
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None


def test_delete_by_owner_removes_it_and_cascades_chunks(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
        assert len(_chunk_rows(uow, document.id)) == 0
    assert fetched is None


def test_lock_true_takes_a_row_lock(repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner) -> None:
    """Smoke test: `lock=True` must not error and must still return the row —
    concurrent-blocking behavior itself needs two connections and is exercised at the
    use-case level (test_replace_document.py's retry tests), not duplicated here."""
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
    assert fetched is not None


def test_add_of_another_owner_s_document_raises_integrity_error(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """The adapter has no owner to compare a document's with, so what refuses a document
    written into someone else's scope is the policy's `WITH CHECK`: a
    `psycopg.errors.InsufficientPrivilege`, which `translate_db_errors()` turns into
    `IntegrityError` — a defect, as the port declares, since a use case binds the very
    owner it builds the document for."""
    document = make_document_with_chunks(owner="someone-else")
    with pytest.raises(IntegrityError), as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        assert repo.get(document.id) is None
