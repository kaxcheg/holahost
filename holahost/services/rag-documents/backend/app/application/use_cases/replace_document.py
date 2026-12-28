"""Replace a document's content: open its next upload and queue that upload's indexing."""

from __future__ import annotations

from application.dto.documents import DocumentView, ReplaceDocumentCmd
from application.exceptions import (
    InvalidPayloadError,
    NotFoundError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from application.limits import MAX_UPLOAD_SIZE
from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources, SourceFile
from application.ports.uow import UnitOfWork
from domain.exceptions import DomainValidationError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import MAX_DOCUMENT_NAME_LENGTH, DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.mime_type import ALLOWED_MIME_TYPES, MimeType
from domain.value_objects.owner_subject import OwnerSubject


class ReplaceDocumentUseCase:
    """Open the next upload of an existing document, keeping its id, and queue its
    indexing. What a search serves is not touched: it changes when the worker has indexed
    the new upload, and stays if that fails."""

    def __init__(
        self,
        *,
        documents_repo: DocumentsRepo,
        document_sources: DocumentSources,
        indexing_queue: IndexingQueue,
        owner_scope: OwnerScope,
        uow: UnitOfWork,
    ) -> None:
        self.documents_repo = documents_repo
        self.document_sources = document_sources
        self.indexing_queue = indexing_queue
        self.owner_scope = owner_scope
        self.uow = uow

    def execute(self, cmd: ReplaceDocumentCmd) -> DocumentView:
        """Accept the replacement.

        :raises DomainValidationError: with `field` unset — a VO/entity invariant no
            caller input could have violated. Passed through deliberately: the
            interface layer answers `500` with the reason in the log alone
            (`interface/http/errors.py`). The `field`-carrying ones are caught and
            translated below, each at the construction that can raise it.
        :raises UnsupportedMediaTypeError: see `CreateDocumentUseCase.execute`.
        :raises InvalidPayloadError: `cmd.name` (if given) is empty, too long, or has
            control chars.
        :raises UploadTooLargeError: see `CreateDocumentUseCase.execute`.
        :raises NotFoundError: the document does not exist, or belongs to another owner.
        :raises IndexingUnavailableError: conscious pass-through, as in
            `CreateDocumentUseCase.execute` — the upload is rolled back.
        :raises StorageUnavailableError: conscious pass-through.
        :raises ConcurrentUpdateError: conscious pass-through, not retried here: every
            write of a document takes its one lock first, so two cannot deadlock, and READ
            COMMITTED raises no serialization failure — what is left is a statement that
            outran its timeout, which a retry would only repeat. The client repeats the
            request.
        :raises IntegrityError: conscious pass-through.
        """
        owner = OwnerSubject(cmd.owner)
        document_id = DocumentId.from_str(cmd.document_id)

        # Every check that needs nothing from storage, before any transaction: an upload
        # the request refuses must not take the document's lock.
        try:
            mime_type = MimeType(cmd.mime_type)
        except DomainValidationError as e:
            raise UnsupportedMediaTypeError(allowed=tuple(sorted(ALLOWED_MIME_TYPES))) from e

        new_name: DocumentName | None = None
        if cmd.name is not None:
            try:
                new_name = DocumentName(cmd.name)
            except DomainValidationError as e:
                raise InvalidPayloadError(
                    field=e.field or "name", limit=MAX_DOCUMENT_NAME_LENGTH
                ) from e

        if len(cmd.content) > MAX_UPLOAD_SIZE:
            raise UploadTooLargeError(limit=MAX_UPLOAD_SIZE, actual=len(cmd.content))

        source = SourceFile(mime_type, cmd.content)

        with self.uow:
            self.owner_scope.bind(owner)
            # Locked at once: there is no pipeline left to keep out of the transaction, and
            # the lock is what orders this upload against the worker's writes and a
            # deletion.
            document = self.documents_repo.get(document_id, lock=True)
            if document is None:
                raise NotFoundError
            if document.status is DocumentStatus.PENDING:
                # The upload being superseded: its task, queued or running, will find a
                # newer version and do nothing.
                self.document_sources.delete(document_id, document.version)
            document.submit(new_name)
            self.documents_repo.update(document)  # chunks None: they stay
            self.document_sources.put(document_id, document.version, source)
            # Last, as in `create_document`: after the writes, before the commit.
            self.indexing_queue.enqueue(document_id, document.version, owner)

        return DocumentView.of(document)
