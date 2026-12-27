"""Read a document's metadata."""

from __future__ import annotations

from application.dto.documents import DocumentView, GetDocumentCmd
from application.exceptions import NotFoundError
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.uow import UnitOfWork
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject


class GetDocumentUseCase:
    """Read a document's metadata. No file or chunk text is ever returned."""

    def __init__(
        self, *, documents_repo: DocumentsRepo, owner_scope: OwnerScope, uow: UnitOfWork
    ) -> None:
        self.documents_repo = documents_repo
        self.owner_scope = owner_scope
        self.uow = uow

    def execute(self, cmd: GetDocumentCmd) -> DocumentView:
        """Read the document's current view.

        :raises DomainValidationError: with `field` unset — a VO invariant no caller
            input could have violated (e.g. a malformed ``document_id`` that
            interface-layer shape validation should already have rejected). Passed
            through deliberately: nothing here can turn an internal defect into a
            client-fixable answer, and the interface layer answers `500` with the
            reason in the log alone (`interface/http/errors.py`).
        :raises NotFoundError: the document does not exist, or belongs to another owner.
        :raises StorageUnavailableError: conscious pass-through.
        :raises ConcurrentUpdateError: conscious pass-through — a plain read, not
            retried — only replace and delete retry on conflict.
        :raises IntegrityError: conscious pass-through.
        """
        owner = OwnerSubject(cmd.owner)
        # No lock: one read, so one snapshot, with nothing to disagree with (README, "READ
        # COMMITTED is enough"). A second read here would need the lock, or the trade-off
        # search accepts. Still runs inside a transaction — every DocumentsRepo call does,
        # uow is the sole boundary.
        with self.uow:
            self.owner_scope.bind(owner)
            document = self.documents_repo.get(DocumentId.from_str(cmd.document_id))
            if document is None:
                raise NotFoundError
        return DocumentView.of(document)
