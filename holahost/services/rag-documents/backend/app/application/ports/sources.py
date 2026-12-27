"""Port for the uploaded files a document's uploads were made from."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType


@dataclass(frozen=True, slots=True)
class SourceFile:
    """An uploaded file as it was received: its format and its bytes.

    An application-layer transit type, not a domain value object: it never becomes a
    field of `Document`, and a read of a document never loads it.

    :param mime_type: The file's content-sniffed format.
    :param content: The file's bytes, whole.
    """

    mime_type: MimeType
    content: bytes


class DocumentSources(Protocol):
    """Stores the file of each upload that is still of use: the upload whose content is
    served, and the one waiting to be indexed — at most two per document. A file is
    addressed by the document *and* the upload's version, so an upload's file can never
    be mistaken for another's.

    Knows no owner, like ``DocumentsRepo``. Every method is called inside an open unit of
    work whose transaction the use case has scoped to one (``OwnerScope.bind``), and sees
    and writes that owner's files only.

    Concurrency: takes no lock of its own. The files of a document are ordered by that
    document's lock, which the caller already holds — from
    ``DocumentsRepo.get(..., lock=True)``, or from ``DocumentsRepo.add`` for a document it
    has just created.
    """

    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None:
        """Store the file of one upload.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect) — among
                them a file already stored for this upload, and a document that does not
                exist or belongs to another owner.
        """
        ...

    def get(self, document_id: DocumentId, version: int) -> SourceFile | None:
        """Read the file of one upload.

        Returns:
            The file, or ``None`` if none is stored for that upload — or the document
            belongs to another owner, which is indistinguishable.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this read.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...

    def delete(self, document_id: DocumentId, version: int) -> None:
        """Delete the file of one upload.

        The caller asks for an end state — "that file is gone" — so finding nothing to
        delete is not a refusal, and a retried transaction reaches the same state.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...

    def delete_others(self, document_id: DocumentId, version: int) -> None:
        """Delete every file of the document except the named upload's.

        An end state again — "only this one is left" — so finding nothing to delete is
        not a refusal.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this write.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...
