"""`DjangoDocumentSources` against a real Postgres — the same contract, case for case, as
`sqlalchemy/test_document_sources.py` holds the SQLAlchemy adapter to.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role. The adapter knows no owner: every transaction
here is scoped the way a use case scopes its own (`as_owner`), and what another owner can
and cannot reach is Postgres row-level security's doing — `document_sources` has no owner
column and derives a row's visibility through its document.

The adapter takes no lock of its own: its caller holds the document's (the port's
contract), so every transaction here that writes takes it first (`hold`) — the suite's
database refuses the write otherwise.

The adapters are imported inside fixtures rather than at the top: they import the ORM's
models, which exist only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from sqlalchemy import create_engine, text
from tests._support.builders import make_document_with_chunks
from tests._support.db import AsOwner, build_test_uow, hold, owner_transaction

from application.ports.exceptions import IntegrityError
from application.ports.sources import SourceFile
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType

if TYPE_CHECKING:
    from infrastructure.db.django.document_sources import DjangoDocumentSources
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

pytestmark = pytest.mark.integration

_PDF = SourceFile(MimeType("application/pdf"), b"%PDF-1.7 \x00\xff binary, not text")
_TEXT = SourceFile(MimeType("text/plain"), b"plain text")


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
def sources(django_app: ASGIApp) -> DjangoDocumentSources:
    """Takes no unit of work: the ORM runs on the thread's connection, in the transaction
    `as_owner` opens around each call."""
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.document_sources import DjangoDocumentSources

    return DjangoDocumentSources()


@pytest.fixture
def repo(django_app: ASGIApp) -> DjangoDocumentsRepo:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo()


@pytest.fixture
def document(repo: DjangoDocumentsRepo, as_owner: AsOwner) -> Document:
    """A stored document of `user-1`, for a file to belong to."""
    stored = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(stored)
    return stored


def _stored_versions(uow: DjangoUnitOfWork, document_id: DocumentId) -> list[int]:
    """Reads `document_sources` directly, bypassing the adapter's own queries. Inside a
    scoped transaction, like any other statement: RLS applies to this raw query too."""
    with uow.connection().cursor() as cursor:
        cursor.execute("SELECT version FROM document_sources WHERE document_id = %s", [document_id])
        return sorted(row[0] for row in cursor.fetchall())


def test_put_then_get_roundtrips_the_bytes_and_the_format(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)
    with as_owner("user-1"):
        fetched = sources.get(document.id, 1)

    assert fetched == _PDF
    assert fetched is not None
    assert isinstance(fetched.content, bytes)


def test_the_file_travels_apart_from_the_statement_that_stores_it(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
    uow: DjangoUnitOfWork,
    pg_dsn: str,
) -> None:
    """Bound by the server, as on the SQLAlchemy stack — not spliced into the statement's
    text, which is what Postgres shows of a session to others and writes whole to its log
    when the statement fails. A guest's guidebook, door codes and Wi-Fi passwords in it,
    has no place there. Read from another session, as anyone watching would see it."""
    secret = SourceFile(MimeType("text/plain"), b"Wi-Fi: guest / pass1234")
    with as_owner("user-1"):
        hold(repo, document.id)
        with uow.connection().cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            (pid,) = cursor.fetchone()
        sources.put(document.id, 1, secret)
        statement = _last_statement_of(pg_dsn, pid)

    assert "INSERT" in statement.upper()
    assert secret.content.hex() not in statement
    assert "pass1234" not in statement


def _last_statement_of(pg_dsn: str, pid: int) -> str:
    """The text of the last statement session `pid` ran, as `pg_stat_activity` shows it to
    another session of the same role."""
    engine = create_engine(pg_dsn)
    try:
        with engine.connect() as watcher:
            query = watcher.execute(
                text("SELECT query FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
            ).scalar_one()
    finally:
        engine.dispose()
    found: str = query
    return found


def test_a_file_is_addressed_by_the_upload_s_version(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)

    with as_owner("user-1"):
        assert sources.get(document.id, 1) == _PDF
        assert sources.get(document.id, 2) == _TEXT
        assert sources.get(document.id, 3) is None


def test_another_owner_s_file_is_indistinguishable_from_a_missing_one(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("someone-else"):
        assert sources.get(document.id, 1) is None


def test_put_for_another_owner_s_document_raises_integrity_error(
    uow: DjangoUnitOfWork,
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    """The policy's `WITH CHECK`, not the adapter: the document is not visible in this
    transaction, so a file for it cannot be written from it."""
    with pytest.raises(IntegrityError), as_owner("someone-else"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == []


def test_a_second_file_for_the_same_upload_raises_integrity_error(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)

    with pytest.raises(IntegrityError), as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _TEXT)


def test_delete_removes_one_upload_s_file(
    uow: DjangoUnitOfWork,
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)
        sources.delete(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [1]


def test_deleting_what_is_not_there_is_not_a_refusal(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.delete(document.id, 7)
        sources.delete_others(document.id, 7)


def test_another_owner_cannot_delete_a_file(
    uow: DjangoUnitOfWork,
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("someone-else"):
        hold(repo, document.id)
        sources.delete(document.id, 1)
        sources.delete_others(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [1]


def test_delete_others_leaves_only_the_named_upload_s_file(
    uow: DjangoUnitOfWork,
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    another = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(another)  # held from here, by `add`
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)
        sources.put(another.id, 1, _PDF)
        sources.delete_others(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [2]
        assert _stored_versions(uow, another.id) == [1]


def test_deleting_the_document_deletes_its_files(
    uow: DjangoUnitOfWork,
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
) -> None:
    """The cascade is the database's, as it is for the chunks: the model tells the ORM to
    leave the files alone (`DO_NOTHING`)."""
    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)
        repo.delete(document.id)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == []


def test_what_one_stack_stored_the_other_reads(
    sources: DjangoDocumentSources,
    repo: DjangoDocumentsRepo,
    document: Document,
    as_owner: AsOwner,
    pg_dsn: str,
) -> None:
    """The two adapters share the rows, not just the table definition: a file the Django
    adapter stored is the same file, byte for byte, to the SQLAlchemy one — which is what
    lets a worker of either stack index an upload the other accepted."""
    from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
    from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

    with as_owner("user-1"):
        hold(repo, document.id)
        sources.put(document.id, 1, _PDF)

    other_uow = build_test_uow(pg_dsn)
    try:
        with owner_transaction(other_uow, SqlAlchemyOwnerScope(other_uow), "user-1"):
            fetched = SqlAlchemyDocumentSources(other_uow).get(document.id, 1)
    finally:
        other_uow.dispose()

    assert fetched == _PDF
