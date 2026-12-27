"""`SqlAlchemyDocumentSources` against a real Postgres, under the unprivileged role.

The adapter knows no owner, like the documents repository beside it: every transaction here
is scoped the way a use case scopes its own (`as_owner`), and what another owner can and
cannot reach is Postgres row-level security's doing — `document_sources` has no owner column
and derives a row's visibility through its document.

The adapter takes no lock of its own: its caller holds the document's (the port's contract),
so every transaction here that writes takes it first (`held`) — the suite's database refuses
the write otherwise.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from tests._support.builders import make_document_with_chunks
from tests._support.db import AsOwner, hold

from application.ports.exceptions import IntegrityError
from application.ports.sources import SourceFile
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType
from infrastructure.db.sqlalchemy import schema
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo

pytestmark = pytest.mark.integration

_PDF = SourceFile(MimeType("application/pdf"), b"%PDF-1.7 \x00\xff binary, not text")
_TEXT = SourceFile(MimeType("text/plain"), b"plain text")

Held = Callable[..., None]


@pytest.fixture
def sources(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentSources:
    return SqlAlchemyDocumentSources(uow)


@pytest.fixture
def held(uow: SqlAlchemyUnitOfWork) -> Held:
    """`held(document.id)` in an open transaction: the document's lock, as a caller of the
    port holds it."""
    repo = SqlAlchemyDocumentsRepo(uow)
    return lambda *document_ids: hold(repo, *document_ids)


@pytest.fixture
def document(uow: SqlAlchemyUnitOfWork, as_owner: AsOwner) -> Document:
    """A stored document of `user-1`, for a file to belong to."""
    stored = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        SqlAlchemyDocumentsRepo(uow).add(stored)
    return stored


def _stored_versions(uow: SqlAlchemyUnitOfWork, document_id: DocumentId) -> list[int]:
    """Reads `document_sources` directly, bypassing the adapter's own SQL. Inside a scoped
    transaction, like any other statement: RLS applies to this raw query too."""
    table = schema.document_sources
    rows = uow.connection().execute(
        table.select().with_only_columns(table.c.version).where(table.c.document_id == document_id)
    )
    return sorted(row[0] for row in rows)


def test_put_then_get_roundtrips_the_bytes_and_the_format(
    sources: SqlAlchemyDocumentSources, document: Document, as_owner: AsOwner, held: Held
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)
    with as_owner("user-1"):
        fetched = sources.get(document.id, 1)

    assert fetched == _PDF
    assert fetched is not None
    assert isinstance(fetched.content, bytes)


def test_a_file_is_addressed_by_the_upload_s_version(
    sources: SqlAlchemyDocumentSources, document: Document, as_owner: AsOwner, held: Held
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)

    with as_owner("user-1"):
        assert sources.get(document.id, 1) == _PDF
        assert sources.get(document.id, 2) == _TEXT
        assert sources.get(document.id, 3) is None


def test_another_owner_s_file_is_indistinguishable_from_a_missing_one(
    sources: SqlAlchemyDocumentSources, document: Document, as_owner: AsOwner, held: Held
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("someone-else"):
        assert sources.get(document.id, 1) is None


def test_put_for_another_owner_s_document_raises_integrity_error(
    uow: SqlAlchemyUnitOfWork,
    sources: SqlAlchemyDocumentSources,
    document: Document,
    as_owner: AsOwner,
    held: Held,
) -> None:
    """The policy's `WITH CHECK`, not the adapter: the document is not visible in this
    transaction, so a file for it cannot be written from it."""
    with pytest.raises(IntegrityError), as_owner("someone-else"):
        held(document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == []


def test_a_second_file_for_the_same_upload_raises_integrity_error(
    sources: SqlAlchemyDocumentSources, document: Document, as_owner: AsOwner, held: Held
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)

    with pytest.raises(IntegrityError), as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _TEXT)


def test_delete_removes_one_upload_s_file(
    uow: SqlAlchemyUnitOfWork,
    sources: SqlAlchemyDocumentSources,
    document: Document,
    as_owner: AsOwner,
    held: Held,
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)
        sources.delete(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [1]


def test_deleting_what_is_not_there_is_not_a_refusal(
    sources: SqlAlchemyDocumentSources, document: Document, as_owner: AsOwner, held: Held
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.delete(document.id, 7)
        sources.delete_others(document.id, 7)


def test_another_owner_cannot_delete_a_file(
    uow: SqlAlchemyUnitOfWork,
    sources: SqlAlchemyDocumentSources,
    document: Document,
    as_owner: AsOwner,
    held: Held,
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)

    with as_owner("someone-else"):
        held(document.id)
        sources.delete(document.id, 1)
        sources.delete_others(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [1]


def test_delete_others_leaves_only_the_named_upload_s_file(
    uow: SqlAlchemyUnitOfWork,
    sources: SqlAlchemyDocumentSources,
    document: Document,
    as_owner: AsOwner,
    held: Held,
) -> None:
    another = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        SqlAlchemyDocumentsRepo(uow).add(another)  # held from here, by `add`
        held(document.id)
        sources.put(document.id, 1, _PDF)
        sources.put(document.id, 2, _TEXT)
        sources.put(another.id, 1, _PDF)
        sources.delete_others(document.id, 2)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == [2]
        assert _stored_versions(uow, another.id) == [1]


def test_deleting_the_document_deletes_its_files(
    uow: SqlAlchemyUnitOfWork,
    sources: SqlAlchemyDocumentSources,
    document: Document,
    as_owner: AsOwner,
    held: Held,
) -> None:
    with as_owner("user-1"):
        held(document.id)
        sources.put(document.id, 1, _PDF)
        SqlAlchemyDocumentsRepo(uow).delete(document.id)

    with as_owner("user-1"):
        assert _stored_versions(uow, document.id) == []
