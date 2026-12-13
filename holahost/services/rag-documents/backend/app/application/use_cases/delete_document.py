"""Delete a document."""

from __future__ import annotations

from dataclasses import dataclass

from holahost_db import retry_on_concurrent_update

from application.dto.documents import DeleteDocumentCmd
from application.exceptions import NotFoundError
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.uow import UnitOfWork
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject


@dataclass
class DeleteDocumentUseCase:
    """Delete a document and its chunks (cascade) in one locked transaction."""

    documents_repo: DocumentsRepo
    owner_scope: OwnerScope
    uow: UnitOfWork

    def execute(self, cmd: DeleteDocumentCmd) -> None:
        """Delete the document, retrying on a concurrency conflict.

        :raises DomainValidationError: with `field` unset — a VO invariant no caller
            input could have violated (e.g. a malformed ``document_id`` that
            interface-layer shape validation should already have rejected). Passed
            through deliberately: nothing here can turn an internal defect into a
            client-fixable answer, and the interface layer answers `500` with the
            reason in the log alone (`interface/http/errors.py`).
        :raises NotFoundError: the document does not exist, or belongs to another
            owner — including on a second call for an already-deleted document
            (delete is idempotent by observable effect).
        :raises StorageUnavailableError: conscious pass-through.
        :raises ConcurrentUpdateError: re-raised only after being retried twice.
        :raises IntegrityError: conscious pass-through.
        """
        doc_id = DocumentId.from_str(cmd.document_id)
        owner = OwnerSubject(cmd.owner)

        def _delete() -> None:
            with self.uow:
                # Inside the retried block: a retry is a new transaction, and the scope
                # went with the one that was rolled back.
                self.owner_scope.bind(owner)
                # Locked: idempotent delete must not race a concurrent
                # replace/delete on the same document.
                document = self.documents_repo.get(doc_id, lock=True)
                if document is None:
                    raise NotFoundError
                self.documents_repo.delete(doc_id)

        retry_on_concurrent_update(_delete)
