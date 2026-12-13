from __future__ import annotations

from typing import Any

from holahost_django import translate_db_errors

from application.exceptions import NotFoundError
from domain.entities.chunk import Chunk
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.django.models import ChunkRow, DocumentRow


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


def _document_from_row(row: DocumentRow) -> Document:
    return Document.from_repo(
        id=DocumentId(bytes=row.id.bytes),
        owner=OwnerSubject(row.owner_subject),
        name=DocumentName(row.name),
        mime_type=MimeType(row.mime_type),
        chunk_count=row.chunk_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _chunk_row(chunk: Chunk) -> ChunkRow:
    return ChunkRow(
        id=chunk.id,
        document_id=chunk.document_id,
        idx=chunk.index.value,
        text=chunk.text,
        page=chunk.page.value,
        embedding=list(chunk.embedding.value),
    )


class DjangoDocumentsRepo:
    """Adapter for the `DocumentsRepo` port (application/ports/repos.py) over Django ORM —
    persists `Document` rows together with the `Chunk` rows they own: one repo for the
    aggregate, chunks are never written independently.

    The same contract, statement for statement, as `SqlAlchemyDocumentsRepo`; what differs
    is how a statement reaches the transaction. The ORM runs on the calling thread's
    connection implicitly, so this adapter holds no unit of work and passes no connection
    around: a statement lands in whatever transaction the use case has open on the thread.
    Opening one is the use case's — the transaction is where its atomicity, its row lock
    and its owner scope live — and nothing here checks that it did.

    Knows no owner and filters by none in its own queries: isolation is Postgres RLS, on
    the transaction the use case scoped through `DjangoOwnerScope`. A document that is not
    the transaction's owner's is invisible to `get`, `update` and `delete`, and refused on
    `add` by the policy's `WITH CHECK` — an `IntegrityError`.
    """

    def add(self, document: Document) -> None:
        if document.chunks is None:
            raise RuntimeError("add() called with unset chunks")
        with translate_db_errors():
            DocumentRow.objects.create(**_document_values(document))
            ChunkRow.objects.bulk_create([_chunk_row(c) for c in document.chunks])

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        rows = DocumentRow.objects.filter(pk=document_id)
        if lock:
            rows = rows.select_for_update()
        with translate_db_errors():
            row = rows.first()
        return _document_from_row(row) if row is not None else None

    def update(self, document: Document) -> None:
        values = _document_values(document)
        del values["id"]
        with translate_db_errors():
            updated = DocumentRow.objects.filter(pk=document.id).update(**values)
            if updated == 0:
                raise NotFoundError
            if document.chunks is not None:
                ChunkRow.objects.filter(document_id=document.id).delete()
                ChunkRow.objects.bulk_create([_chunk_row(c) for c in document.chunks])

    def delete(self, document_id: DocumentId) -> None:
        with translate_db_errors():
            # One DELETE on `documents`. The chunks go with it by the foreign key's
            # `ON DELETE CASCADE`, in the database: the model declares `DO_NOTHING`, so the
            # ORM neither loads them nor deletes them itself.
            deleted, _ = DocumentRow.objects.filter(pk=document_id).delete()
            if deleted == 0:
                raise NotFoundError
