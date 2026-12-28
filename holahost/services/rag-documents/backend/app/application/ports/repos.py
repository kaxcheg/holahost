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

    Concurrency: a document has one lock, and it is on its **identifier** — held whether or
    not its row exists yet. ``get(..., lock=True)`` takes it, and so does ``add`` — for a
    document whose row nobody else can see until the adding transaction commits. The
    requirement behind that: a locking read must *wait* for a transaction that is still
    creating the document, or writing it, so that what it then reads is final — the
    document as last committed, or the fact that there is none. A lock on the row cannot
    give this; while the document is being created there is no row to wait on. Every
    write of a document happens under this lock — ``add`` takes it, ``update`` and
    ``delete`` come after ``get(..., lock=True)`` — so nothing else is locked besides.
    The lock is the document's as its owner's transactions take it: a transaction scoped
    to another owner, who may know the identifier but sees no document, takes no part in
    it — it neither waits for the owner's writes nor holds them up.
    Which mechanism holds an identifier is the implementation's business.
    """

    def add(self, document: Document) -> None:
        """Insert a new document row — and its chunks, if it has been indexed already
        (``document.chunks`` is set). A document created pending has none.

        Concurrency: holds the new document, by its identifier, until the enclosing
        ``UnitOfWork`` commits or rolls back.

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
            lock: If ``True``, wait for any transaction that holds this document —
                writing it, or still creating it — and then hold it until the enclosing
                ``UnitOfWork`` commits or rolls back. Mandatory before every write to an
                existing document; not needed for a plain read or a search.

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

        If ``document.chunks`` is ``None`` (the chunks did not change: a new upload was
        opened, an attempt counted, a failure recorded, the name changed), the chunk rows
        are left untouched. If it is a list (``Document.complete`` was called), the
        document's chunk rows are replaced wholesale with it.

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
        """Delete a document row and everything stored under it: its chunks and the files
        its uploads were made from.

        Concurrency: call inside the transaction opened by ``get(..., lock=True)``.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
            NotFoundError: the document does not exist, or belongs to another owner —
                only reachable as a caller defect (same reasoning as ``update``).
        """
        ...
