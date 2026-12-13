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
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy import schema


def _document_values(document: Document) -> dict[str, Any]:
    return {
        "id": document.id,
        "owner_subject": document.owner.value,
        "name": document.name.value,
        "mime_type": document.mime_type.value,
        "chunk_count": document.chunk_count,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }


def _document_from_row(row: RowMapping) -> Document:
    return Document.from_repo(
        id=DocumentId(bytes=row["id"].bytes),
        owner=OwnerSubject(row["owner_subject"]),
        name=DocumentName(row["name"]),
        mime_type=MimeType(row["mime_type"]),
        chunk_count=row["chunk_count"],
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
        if document.chunks is None:
            raise RuntimeError("add() called with unset chunks")
        with translate_db_errors():
            conn = self._connection()
            conn.execute(sa.insert(schema.documents).values(_document_values(document)))
            conn.execute(sa.insert(schema.chunks), [_chunk_values(c) for c in document.chunks])

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        stmt = sa.select(schema.documents).where(schema.documents.c.id == document_id)
        if lock:
            stmt = stmt.with_for_update()
        with translate_db_errors():
            row = self._connection().execute(stmt).mappings().one_or_none()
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
                conn.execute(sa.insert(schema.chunks), [_chunk_values(c) for c in document.chunks])

    def delete(self, document_id: DocumentId) -> None:
        with translate_db_errors():
            result = self._connection().execute(
                sa.delete(schema.documents).where(schema.documents.c.id == document_id)
            )
            if result.rowcount == 0:
                raise NotFoundError
