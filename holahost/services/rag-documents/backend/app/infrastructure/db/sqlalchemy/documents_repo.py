from __future__ import annotations

from typing import Any

# The statement constructors go by `sa.`: imported by name, `update` and `delete` would read
# as this adapter's own methods of the same names.
import sqlalchemy as sa
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, translate_db_errors
from sqlalchemy import Connection, RowMapping

from application.exceptions import NotFoundError
from domain.entities.chunk import Chunk
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.document_lock import lock_document_statement
from infrastructure.db.sqlalchemy import schema

_LOCK_DOCUMENT = sa.text(lock_document_statement(":id"))

# Rows per INSERT statement. One statement for a whole document does not fit the session's
# statement timeout once a document holds thousands of chunks, and a statement per row is
# as many round trips made while the document is held.
CHUNK_INSERT_BATCH = 500


def _document_values(document: Document) -> dict[str, Any]:
    failure = document.failure
    return {
        "id": document.id,
        "owner_subject": document.owner.value,
        "name": document.name.value,
        "mime_type": document.mime_type.value,
        "chunk_count": document.chunk_count,
        "status": document.status.value,
        "version": document.version,
        "attempts": document.attempts,
        "failure_code": failure.code if failure is not None else None,
        # A failure with nothing to detail is stored as `{}`: NULL means "not failed".
        "failure_details": dict(failure.details) if failure is not None else None,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }


def _document_from_row(row: RowMapping) -> Document:
    failure = (
        IndexingFailure(row["failure_code"], row["failure_details"])
        if row["failure_code"] is not None
        else None
    )
    return Document.from_repo(
        id=DocumentId(bytes=row["id"].bytes),
        owner=OwnerSubject(row["owner_subject"]),
        name=DocumentName(row["name"]),
        mime_type=MimeType(row["mime_type"]),
        chunk_count=row["chunk_count"],
        status=DocumentStatus(row["status"]),
        failure=failure,
        version=row["version"],
        attempts=row["attempts"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _chunk_values(chunk: Chunk) -> dict[str, Any]:
    return {
        "id": chunk.id,
        "document_id": chunk.document_id,
        "idx": chunk.index.value,
        "text": chunk.text,
        "page": chunk.page.value,
        "embedding": list(chunk.embedding.value),
    }


def _hold(conn: Connection, document_id: DocumentId) -> None:
    """Take the document's lock, by its owner and identifier, until the transaction ends —
    the one lock a document has (`infrastructure.db.document_lock` says how it is keyed and
    why the owner is in it).

    An advisory lock keyed by the identifier rather than a lock on the row, because the
    port asks for more than a row lock can give: a locking read has to wait for a
    transaction that is still *creating* the document, and that transaction's row is
    invisible to everyone else — there is nothing to wait on. `add()` takes this lock, so
    a `get(lock=True)` for the same identifier waits for it. Two identifiers hashing to
    one key only wait on each other; nothing is read by the key.

    No lock on the row besides: every write of a document is made under this one (`add`
    takes it, `update` and `delete` come after `get(lock=True)`), and a read that follows
    it sees what the previous holder committed — this lock is a statement of its own, and
    every session runs READ COMMITTED, a snapshot per statement
    (`holahost_db.TRANSACTION_ISOLATION` says why).
    """
    conn.execute(_LOCK_DOCUMENT, {"id": str(document_id)})


def _insert_chunks(conn: Connection, chunks: list[Chunk]) -> None:
    # One `INSERT` with the rows as its parameter sets, per batch — not one statement
    # built around the rows (`.values([...])`): that one differs with every batch, so it
    # cannot be cached, and compiling it is time spent while the document is held.
    insert = sa.insert(schema.chunks)
    for start in range(0, len(chunks), CHUNK_INSERT_BATCH):
        batch = chunks[start : start + CHUNK_INSERT_BATCH]
        conn.execute(insert, [_chunk_values(c) for c in batch])


class SqlAlchemyDocumentsRepo:
    """Adapter for the `DocumentsRepo` port (application/ports/repos.py) — persists
    `Document` rows together with the `Chunk` rows they own — one repo for the aggregate,
    chunks are never written independently. Runs on `uow.active_connection`: every call
    happens inside an active transaction, so there is no standalone-connection branch
    here.

    Knows no owner and filters by none in its own SQL: isolation is Postgres RLS, on the
    transaction the use case scoped through `SqlAlchemyOwnerScope`. A document that is not
    the transaction's owner's is invisible to `get`, `update` and `delete`, and refused on
    `add` by the policy's `WITH CHECK` — an `IntegrityError`.
    """

    def __init__(self, uow: SqlAlchemyUnitOfWork) -> None:
        self._uow = uow

    def _connection(self) -> Connection:
        return self._uow.connection()

    def add(self, document: Document) -> None:
        with translate_db_errors():
            conn = self._connection()
            _hold(conn, document.id)
            conn.execute(sa.insert(schema.documents).values(_document_values(document)))
            if document.chunks is not None:
                _insert_chunks(conn, document.chunks)

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        stmt = sa.select(schema.documents).where(schema.documents.c.id == document_id)
        with translate_db_errors():
            conn = self._connection()
            if lock:
                # Before the read: once this is granted, whoever was creating or writing
                # the document has committed or rolled back, and the row below is final.
                _hold(conn, document_id)
            row = conn.execute(stmt).mappings().one_or_none()
        return _document_from_row(row) if row is not None else None

    def update(self, document: Document) -> None:
        values = _document_values(document)
        del values["id"]
        with translate_db_errors():
            conn = self._connection()
            result = conn.execute(
                sa.update(schema.documents)
                .where(schema.documents.c.id == document.id)
                .values(values)
            )
            if result.rowcount == 0:
                raise NotFoundError
            if document.chunks is not None:
                conn.execute(
                    sa.delete(schema.chunks).where(schema.chunks.c.document_id == document.id)
                )
                _insert_chunks(conn, document.chunks)

    def delete(self, document_id: DocumentId) -> None:
        with translate_db_errors():
            result = self._connection().execute(
                sa.delete(schema.documents).where(schema.documents.c.id == document_id)
            )
            if result.rowcount == 0:
                raise NotFoundError
