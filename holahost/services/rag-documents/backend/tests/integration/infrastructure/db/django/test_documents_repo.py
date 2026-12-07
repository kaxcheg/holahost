"""`DjangoDocumentsRepo` against a real Postgres — the same contract, case for case, as
`sqlalchemy/test_documents_repo.py` holds the SQLAlchemy adapter to.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role, so the isolation asserted here is Postgres
row-level security and not something the adapter does.

The adapter is imported inside a fixture rather than at the top: it imports the ORM's
models, which exist only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from sqlalchemy import create_engine
from tests._support.builders import make_chunk, make_document_with_chunks

from application.exceptions import NotFoundError
from application.ports.exceptions import IntegrityError
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy import schema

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
def repo_for(uow: DjangoUnitOfWork) -> type[DjangoDocumentsRepo]:
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo


def _count(uow: DjangoUnitOfWork, sql: str, document_id: DocumentId) -> int:
    with uow.connection().cursor() as cursor:
        cursor.execute(sql, [document_id])
        row = cursor.fetchone()
    assert row is not None
    return int(row[0])


def _chunk_count(repo: DjangoDocumentsRepo, uow: DjangoUnitOfWork, document_id: DocumentId) -> int:
    """Counts `chunks` rows directly, bypassing the repo's own queries — needs the
    transaction's owner bound first (RLS applies to this raw query too), which
    `repo._bind_owner()` does using whichever owner `repo` was constructed with."""
    repo._bind_owner()
    return _count(uow, "SELECT count(*) FROM chunks WHERE document_id = %s", document_id)


def test_add_then_get_roundtrips(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with uow:
        repo.add(document)
    with uow:
        fetched = repo.get(document.id)
    assert fetched is not None
    assert fetched.id == document.id
    assert fetched.name.value == document.name.value
    assert fetched.mime_type == document.mime_type
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at
    assert fetched.updated_at == document.updated_at
    assert fetched.chunks is None  # a plain read never loads chunk contents back
    with uow:
        assert _chunk_count(repo, uow, document.id) == 2


def test_get_by_wrong_owner_returns_none(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    owner_repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1")
    with uow:
        owner_repo.add(document)

    other_repo = repo_for(uow, OwnerSubject("someone-else"))
    with uow:
        fetched = other_repo.get(document.id)
    assert fetched is None


def test_update_rename_only_leaves_chunks_untouched(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1", name="Original.pdf", chunk_count=2)
    with uow:
        repo.add(document)

    with uow:
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        assert fetched.chunks is None  # matches ReplaceDocumentUseCase's real pattern
        fetched.rename(DocumentName("Renamed.pdf"))
        repo.update(fetched)

    with uow:
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.name.value == "Renamed.pdf"
        assert refetched.chunk_count == 2
        assert _chunk_count(repo, uow, document.id) == 2


def test_update_replaces_chunks_when_given(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with uow:
        repo.add(document)

    new_chunks = [make_chunk(document_id=document.id, index=i) for i in range(3)]
    with uow:
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        fetched.replace_content(MimeType("text/plain"), new_chunks)
        repo.update(fetched)

    with uow:
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.mime_type.value == "text/plain"
        assert refetched.chunk_count == 3
        assert _chunk_count(repo, uow, document.id) == 3


def test_update_by_wrong_owner_raises_not_found(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """The RLS-bound `WHERE id = ...` matches 0 rows for a transaction bound to a
    different owner — proving the block is Postgres's, not a pre-check the caller
    could have skipped."""
    victim_repo = repo_for(uow, OwnerSubject("victim"))
    victim_document = make_document_with_chunks(owner="victim", name="Original.pdf")
    with uow:
        victim_repo.add(victim_document)

    forged = Document.from_repo(
        id=victim_document.id,
        owner=OwnerSubject("attacker"),
        name=DocumentName("Hacked.pdf"),
        mime_type=victim_document.mime_type,
        chunk_count=victim_document.chunk_count,
        created_at=victim_document.created_at,
        updated_at=victim_document.updated_at,
    )
    attacker_repo = repo_for(uow, OwnerSubject("attacker"))
    with pytest.raises(NotFoundError), uow:
        attacker_repo.update(forged)

    with uow:
        fetched = victim_repo.get(victim_document.id)
    assert fetched is not None
    assert fetched.name.value == "Original.pdf"


def test_delete_by_wrong_owner_raises_not_found(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    owner_repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1")
    with uow:
        owner_repo.add(document)

    other_repo = repo_for(uow, OwnerSubject("someone-else"))
    with pytest.raises(NotFoundError), uow:
        other_repo.delete(document.id)

    with uow:
        fetched = owner_repo.get(document.id)
    assert fetched is not None


def test_delete_by_owner_removes_it_and_cascades_chunks(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """The cascade is the database's: the adapter issues one DELETE on `documents`, and
    the model tells the ORM to leave the chunks alone (`DO_NOTHING`)."""
    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with uow:
        repo.add(document)
        repo.delete(document.id)

    with uow:
        fetched = repo.get(document.id)
        assert _chunk_count(repo, uow, document.id) == 0
    assert fetched is None


def test_lock_true_takes_a_row_lock(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """Smoke test: `lock=True` must not error and must still return the row —
    concurrent-blocking behavior itself needs two connections and is exercised at the
    use-case level (test_replace_document.py's retry tests), not duplicated here."""
    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1")
    with uow:
        repo.add(document)
    with uow:
        fetched = repo.get(document.id, lock=True)
    assert fetched is not None


def test_cross_owner_row_is_invisible_even_via_raw_sql(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """Proves the block is Postgres RLS, not something living in the repo's own code:
    even a raw SQL SELECT bypassing every repo method entirely cannot see another
    owner's row once the transaction is bound to a different owner."""
    victim_repo = repo_for(uow, OwnerSubject("victim"))
    document = make_document_with_chunks(owner="victim")
    with uow:
        victim_repo.add(document)

    attacker_repo = repo_for(uow, OwnerSubject("attacker"))
    with uow:
        attacker_repo._bind_owner()  # bind only — then query raw SQL, not through get()
        visible = _count(uow, "SELECT count(*) FROM documents WHERE id = %s", document.id)
    assert visible == 0


def test_unbound_transaction_sees_no_rows(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """Fails closed: a transaction that never binds an owner sees nothing at all, not
    everything — the safe failure mode if some future code path forgot to bind."""
    owner_repo = repo_for(uow, OwnerSubject("victim"))
    document = make_document_with_chunks(owner="victim")
    with uow:
        owner_repo.add(document)

    with uow:
        visible = _count(uow, "SELECT count(*) FROM documents WHERE id = %s", document.id)
    assert visible == 0


def test_a_call_outside_a_unit_of_work_is_refused(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """What the ORM would otherwise do silently: run the query in a transaction of its
    own, on a connection nobody gives back. The adapter asks the unit of work for its
    connection before anything else, and there is none to give."""
    repo = repo_for(uow, OwnerSubject("user-1"))

    with pytest.raises(RuntimeError, match="no active transaction"):
        repo.get(DocumentId.new())


def test_what_one_stack_wrote_the_other_reads(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo], pg_dsn: str
) -> None:
    """The two adapters share the rows, not just the table definitions: a document the
    Django adapter stored is the same document to the SQLAlchemy one."""
    from tests._support.db import build_test_uow

    from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo

    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with uow:
        repo_for(uow, OwnerSubject("user-1")).add(document)

    other_uow = build_test_uow(pg_dsn)
    try:
        with other_uow:
            fetched = SqlAlchemyDocumentsRepo(other_uow, OwnerSubject("user-1")).get(document.id)
    finally:
        other_uow.dispose()

    assert fetched is not None
    assert fetched.name == document.name
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at


def test_superuser_connection_bypasses_rls(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo], superuser_dsn: str
) -> None:
    """The one thing RLS cannot close, `FORCE` included: a true superuser connection sees
    every row regardless of policy — which is why the application must never be one."""
    owner_repo = repo_for(uow, OwnerSubject("victim"))
    document = make_document_with_chunks(owner="victim")
    with uow:
        owner_repo.add(document)

    engine = create_engine(superuser_dsn)
    with engine.connect() as conn:
        row = (
            conn.execute(schema.documents.select().where(schema.documents.c.id == document.id))
            .mappings()
            .one_or_none()
        )
    engine.dispose()
    assert row is not None


def test_with_check_violation_raises_integrity_error(
    uow: DjangoUnitOfWork, repo_for: type[DjangoDocumentsRepo]
) -> None:
    """Empirically confirms the claimed mapping through Django's own error wrapping: a
    genuine RLS `WITH CHECK` failure is `psycopg.errors.InsufficientPrivilege` behind a
    `django.db.ProgrammingError`, and `translate_db_errors()` turns that into
    `IntegrityError` — reached with the ORM directly, since the adapter's own owner guard
    makes it unreachable through its public API."""
    from holahost_django import translate_db_errors

    from infrastructure.db.django.models import DocumentRow

    repo = repo_for(uow, OwnerSubject("user-1"))
    document = make_document_with_chunks(owner="user-1")
    with pytest.raises(IntegrityError), uow:
        repo._bind_owner()  # transaction bound to "user-1"
        with translate_db_errors():
            DocumentRow.objects.create(
                id=document.id,
                owner_subject="someone-else",  # mismatched vs. the bound owner
                name=document.name.value,
                mime_type=document.mime_type.value,
                chunk_count=document.chunk_count,
                created_at=document.created_at,
                updated_at=document.updated_at,
            )
