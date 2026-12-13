"""`DjangoDocumentsRepo` against a real Postgres — the same contract, case for case, as
`sqlalchemy/test_documents_repo.py` holds the SQLAlchemy adapter to.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role. The adapter knows no owner: every transaction
here is scoped the way a use case scopes its own (`as_owner`), and what another owner can
and cannot reach is then Postgres row-level security's doing, not the adapter's. The scope
itself is `test_owner_scope.py`'s.

The adapters are imported inside fixtures rather than at the top: they import the ORM's
models, which exist only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from tests._support.builders import make_chunk, make_document_with_chunks
from tests._support.db import AsOwner, build_test_uow, owner_transaction

from application.exceptions import NotFoundError
from application.ports.exceptions import IntegrityError
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

if TYPE_CHECKING:
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

pytestmark = pytest.mark.integration


@pytest.fixture
def uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    """Shadows the suite's SQLAlchemy `uow` for this module: every test here runs on
    Django's connection."""
    del django_app  # depended on for what it sets up, not for the application
    return DjangoUnitOfWork()


@pytest.fixture
def as_owner(uow: DjangoUnitOfWork) -> AsOwner:
    """Shadows the suite's SQLAlchemy `as_owner`, as `uow` above does: the scope is bound
    through this stack's adapter, on Django's connection."""
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    scope = DjangoOwnerScope(uow)
    return lambda owner: owner_transaction(uow, scope, owner)


@pytest.fixture
def repo(django_app: ASGIApp) -> DjangoDocumentsRepo:
    """Takes no unit of work: the ORM runs on the thread's connection, in the transaction
    `as_owner` opens around each call."""
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo()


def _chunk_count(uow: DjangoUnitOfWork, document_id: DocumentId) -> int:
    """Counts `chunks` rows directly, bypassing the repo's own queries. Inside a scoped
    transaction, like any other statement: RLS applies to this raw query too."""
    with uow.connection().cursor() as cursor:
        cursor.execute("SELECT count(*) FROM chunks WHERE document_id = %s", [document_id])
        row = cursor.fetchone()
    assert row is not None
    return int(row[0])


def test_add_then_get_roundtrips(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None
    assert fetched.id == document.id
    assert fetched.name.value == document.name.value
    assert fetched.mime_type == document.mime_type
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at
    assert fetched.updated_at == document.updated_at
    assert fetched.chunks is None  # a plain read never loads chunk contents back
    with as_owner("user-1"):
        assert _chunk_count(uow, document.id) == 2


def test_get_by_wrong_owner_returns_none(repo: DjangoDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        fetched = repo.get(document.id)
    assert fetched is None


def test_update_rename_only_leaves_chunks_untouched(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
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
        assert _chunk_count(uow, document.id) == 2


def test_update_replaces_chunks_when_given(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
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
        assert _chunk_count(uow, document.id) == 3


def test_update_by_wrong_owner_raises_not_found(
    repo: DjangoDocumentsRepo, as_owner: AsOwner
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
    repo: DjangoDocumentsRepo, as_owner: AsOwner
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
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """The cascade is the database's: the adapter issues one DELETE on `documents`, and
    the model tells the ORM to leave the chunks alone (`DO_NOTHING`)."""
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
        assert _chunk_count(uow, document.id) == 0
    assert fetched is None


def test_lock_true_takes_a_row_lock(repo: DjangoDocumentsRepo, as_owner: AsOwner) -> None:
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
    repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """The adapter has no owner to compare a document's with, so what refuses a document
    written into someone else's scope is the policy's `WITH CHECK`: a
    `psycopg.errors.InsufficientPrivilege` behind a `django.db.ProgrammingError`, which
    `translate_db_errors()` turns into `IntegrityError` — a defect, as the port declares,
    since a use case binds the very owner it builds the document for."""
    document = make_document_with_chunks(owner="someone-else")
    with pytest.raises(IntegrityError), as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        assert repo.get(document.id) is None


def test_what_one_stack_wrote_the_other_reads(
    repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
) -> None:
    """The two adapters share the rows, not just the table definitions: a document the
    Django adapter stored is the same document to the SQLAlchemy one."""
    from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
    from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    other_uow = build_test_uow(pg_dsn)
    try:
        with owner_transaction(other_uow, SqlAlchemyOwnerScope(other_uow), "user-1"):
            fetched = SqlAlchemyDocumentsRepo(other_uow).get(document.id)
    finally:
        other_uow.dispose()

    assert fetched is not None
    assert fetched.name == document.name
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at
