from __future__ import annotations

from typing import Any

from holahost_django import DjangoUnitOfWork, bind_rls_owner, translate_db_errors

from application.exceptions import NotFoundError
from application.ports.repos import DocumentsRepo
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


class DjangoDocumentsRepo(DocumentsRepo):
    """Adapter for the `DocumentsRepo` port (application/ports/repos.py) over Django ORM —
    persists `Document` rows together with the `Chunk` rows they own: one repo for the
    aggregate, chunks are never written independently.

    The same contract, statement for statement, as `SqlAlchemyDocumentsRepo`; what differs
    is how a statement reaches the transaction. The ORM runs on the calling thread's
    connection implicitly, so nothing here passes one around — but every method begins with
    `_bind_owner()`, which asks the unit of work for its connection and so refuses to run
    outside `with uow:`.

    Owner isolation is enforced by Postgres RLS, bound per call via `_bind_owner()` — no
    method here filters by owner in its own query.
    """

    _uow: DjangoUnitOfWork  # narrows the inherited attribute for this adapter

    def _bind_owner(self) -> None:
        bind_rls_owner(self._uow.connection(), self._owner.value)

    def _add_impl(self, document: Document) -> None:
        if document.owner != self._owner:
            raise RuntimeError("add() called with mismatched owner")
        if document.chunks is None:
            raise RuntimeError("add() called with unset chunks")
        with translate_db_errors():
            DocumentRow.objects.create(**_document_values(document))
            ChunkRow.objects.bulk_create([_chunk_row(c) for c in document.chunks])

    def _get_impl(self, document_id: DocumentId, *, lock: bool) -> Document | None:
        rows = DocumentRow.objects.filter(pk=document_id)
        if lock:
            rows = rows.select_for_update()
        with translate_db_errors():
            row = rows.first()
        return _document_from_row(row) if row is not None else None

    def _update_impl(self, document: Document) -> None:
        if document.owner != self._owner:
            raise RuntimeError("update() called with mismatched owner")
        values = _document_values(document)
        del values["id"]
        with translate_db_errors():
            updated = DocumentRow.objects.filter(pk=document.id).update(**values)
            if updated == 0:
                raise NotFoundError
            if document.chunks is not None:
                ChunkRow.objects.filter(document_id=document.id).delete()
                ChunkRow.objects.bulk_create([_chunk_row(c) for c in document.chunks])

    def _delete_impl(self, document_id: DocumentId) -> None:
        with translate_db_errors():
            # One DELETE on `documents`. The chunks go with it by the foreign key's
            # `ON DELETE CASCADE`, in the database: the model declares `DO_NOTHING`, so the
            # ORM neither loads them nor deletes them itself.
            deleted, _ = DocumentRow.objects.filter(pk=document_id).delete()
            if deleted == 0:
                raise NotFoundError
