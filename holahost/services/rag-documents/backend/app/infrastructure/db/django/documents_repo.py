from __future__ import annotations

from typing import Any

from django.db import connection
from holahost_django import translate_db_errors

from application.exceptions import NotFoundError
from domain.entities.chunk import Chunk
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.django.models import ChunkRow, DocumentRow
from infrastructure.db.document_lock import lock_document_statement

_LOCK_DOCUMENT = lock_document_statement("%s")

# Rows per INSERT statement. One statement for a whole document does not fit the session's
# statement timeout once a document holds thousands of chunks, and a statement per row is
# as many round trips made while the document is held. The same number as the SQLAlchemy
# adapter's.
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


def _document_from_row(row: DocumentRow) -> Document:
    # `or {}` is for the type checker alone, and the one place this mapper is not the
    # SQLAlchemy one word for word: a failure without details is stored as `{}`, never as
    # NULL — the table's `documents_failure_iff_failed` holds that.
    failure = (
        IndexingFailure(row.failure_code, row.failure_details or {})
        if row.failure_code is not None
        else None
    )
    return Document.from_repo(
        id=DocumentId(bytes=row.id.bytes),
        owner=OwnerSubject(row.owner_subject),
        name=DocumentName(row.name),
        mime_type=MimeType(row.mime_type),
        chunk_count=row.chunk_count,
        status=DocumentStatus(row.status),
        failure=failure,
        version=row.version,
        attempts=row.attempts,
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


def _hold(document_id: DocumentId) -> None:
    """Take the document's lock, by its owner and identifier, until the transaction ends —
    the one lock a document has (`infrastructure.db.document_lock` says how it is keyed and
    why the owner is in it).

    An advisory lock keyed by the identifier rather than a lock on the row, because the
    port asks for more than a row lock can give: a locking read has to wait for a
    transaction that is still *creating* the document, and that transaction's row is
    invisible to everyone else — there is nothing to wait on. `add()` takes this lock, so
    a `get(lock=True)` for the same identifier waits for it.

    No lock on the row besides, for the reason `SqlAlchemyDocumentsRepo`'s `_hold` gives:
    every write of a document is made under this one, and the read after it, at READ
    COMMITTED (`holahost_db.TRANSACTION_ISOLATION`), takes a snapshot of its own.

    The statement is `SqlAlchemyDocumentsRepo`'s own (`infrastructure.db.document_lock`),
    because the two stacks have to wait on each other: an upload one stack accepted is
    indexed by whichever stack's worker takes the task. Two keys hashing alike only wait
    on each other; nothing is read by the key.
    """
    with connection.cursor() as cursor:
        cursor.execute(_LOCK_DOCUMENT, [str(document_id)])


def _insert_chunks(chunks: list[Chunk]) -> None:
    ChunkRow.objects.bulk_create([_chunk_row(c) for c in chunks], batch_size=CHUNK_INSERT_BATCH)


class DjangoDocumentsRepo:
    """Adapter for the `DocumentsRepo` port (application/ports/repos.py) over Django ORM —
    persists `Document` rows together with the `Chunk` rows they own: one repo for the
    aggregate, chunks are never written independently.

    The same contract, statement for statement, as `SqlAlchemyDocumentsRepo`; what differs
    is how a statement reaches the transaction. The ORM runs on the calling thread's
    connection implicitly, so this adapter holds no unit of work and passes no connection
    around: a statement lands in whatever transaction the use case has open on the thread.
    Opening one is the use case's — the transaction is where its atomicity, its lock and
    its owner scope live — and nothing here checks that it did.

    Knows no owner and filters by none in its own queries: isolation is Postgres RLS, on
    the transaction the use case scoped through `DjangoOwnerScope`. A document that is not
    the transaction's owner's is invisible to `get`, `update` and `delete`, and refused on
    `add` by the policy's `WITH CHECK` — an `IntegrityError`.
    """

    def add(self, document: Document) -> None:
        with translate_db_errors():
            _hold(document.id)
            DocumentRow.objects.create(**_document_values(document))
            if document.chunks is not None:
                _insert_chunks(document.chunks)

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        rows = DocumentRow.objects.filter(pk=document_id)
        with translate_db_errors():
            if lock:
                # Before the read: once this is granted, whoever was creating or writing
                # the document has committed or rolled back, and the row below is final.
                _hold(document_id)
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
                _insert_chunks(document.chunks)

    def delete(self, document_id: DocumentId) -> None:
        with translate_db_errors():
            # One DELETE on `documents`. The chunks and the stored files go with it by
            # their foreign keys' `ON DELETE CASCADE`, in the database: the models declare
            # `DO_NOTHING`, so the ORM neither loads them nor deletes them itself.
            deleted, _ = DocumentRow.objects.filter(pk=document_id).delete()
            if deleted == 0:
                raise NotFoundError
