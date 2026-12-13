"""Port for persisting and reading documents, together with their owned chunks."""

from __future__ import annotations

from typing import Protocol

from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId


class DocumentsRepo(Protocol):
    """Persists and reads ``Document`` rows together with the ``Chunk`` rows they own —
    one repo per aggregate, so a chunk is written only as part of its document.

    Knows no owner. Every method is called inside an open unit of work whose transaction
    the use case has scoped to one (``OwnerScope.bind``), and sees and writes that owner's
    rows only; "another owner" below means another than the transaction's.
    """

    def add(self, document: Document) -> None:
        """Insert a new document row together with its chunks (``document.chunks``,
        never ``None`` — ``Document.create`` always sets it).

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        """Read a document by id, within the transaction's owner scope.

        A document owned by a different subject is returned as ``None``, identically
        to a document that does not exist at all. The returned
        document's ``chunks`` is always ``None`` — no use case needs chunk contents
        back from a plain read, only ``chunk_count``.

        Args:
            document_id: The document to read.
            lock: If ``True``, issue ``SELECT ... FOR UPDATE`` and hold the row lock
                until the enclosing ``UnitOfWork`` commits or rolls back.

        Returns:
            The document, or ``None`` if it does not exist or belongs to another owner.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this read.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...

    def update(self, document: Document) -> None:
        """Persist changes to an existing document row.

        If ``document.chunks`` is ``None`` (a rename-only change — ``Document.rename``
        never touches ``chunks``), the chunk rows are left untouched. If it is a
        list (``Document.replace_content`` was called), the document's chunk rows are
        replaced wholesale with it.

        Concurrency: call inside the transaction opened by ``get(..., lock=True)``.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
            NotFoundError: the document does not exist, or belongs to another owner —
                only reachable as a caller defect (the established call pattern
                always locks-and-rechecks via ``get(..., lock=True)`` first).
        """
        ...

    def delete(self, document_id: DocumentId) -> None:
        """Delete a document row and its chunks.

        Concurrency: call inside the transaction opened by ``get(..., lock=True)``.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
            NotFoundError: the document does not exist, or belongs to another owner —
                only reachable as a caller defect (same reasoning as ``update``).
        """
        ...
