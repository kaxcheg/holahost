"""Create a new document: accept its first upload and queue its indexing."""

from __future__ import annotations

from application.dto.documents import CreateDocumentCmd, DocumentView
from application.exceptions import (
    InvalidPayloadError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from application.limits import MAX_UPLOAD_SIZE
from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources, SourceFile
from application.ports.uow import UnitOfWork
from domain.entities.document import Document
from domain.exceptions import DomainValidationError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import MAX_DOCUMENT_NAME_LENGTH, DocumentName
from domain.value_objects.mime_type import ALLOWED_MIME_TYPES, MimeType
from domain.value_objects.owner_subject import OwnerSubject


class CreateDocumentUseCase:
    """Store a new document, pending, with the file of its first upload, and queue that
    upload's indexing — all in one transaction. The content is not opened here: whether
    it can be parsed at all is the worker's to find out (`IndexDocumentUseCase`)."""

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

    def execute(self, cmd: CreateDocumentCmd) -> DocumentView:
        """Accept the upload.

        :raises DomainValidationError: with `field` unset — a VO/entity invariant no
            caller input could have violated. Passed through deliberately: the
            interface layer answers `500` with the reason in the log alone
            (`interface/http/errors.py`). The `field`-carrying ones are caught and
            translated below, each at the construction that can raise it.
        :raises UnsupportedMediaTypeError: `cmd.mime_type` is not supported.
        :raises InvalidPayloadError: `cmd.name` is empty, too long, or has control chars.
        :raises UploadTooLargeError: `cmd.content` exceeds `MAX_UPLOAD_SIZE`.
        :raises IndexingUnavailableError: conscious pass-through from `IndexingQueue` —
            already this service's error, answered `503`; leaving the `with` rolls the
            upload back, so nothing is stored.
        :raises StorageUnavailableError: conscious pass-through.
        :raises ConcurrentUpdateError: conscious pass-through — create has no
            pre-existing row to conflict on, so there is nothing for a retry to resolve.
        :raises IntegrityError: conscious pass-through — an internal defect.
        """
        try:
            mime_type = MimeType(cmd.mime_type)
        except DomainValidationError as e:
            raise UnsupportedMediaTypeError(allowed=tuple(sorted(ALLOWED_MIME_TYPES))) from e

        try:
            name = DocumentName(cmd.name)
        except DomainValidationError as e:
            raise InvalidPayloadError(
                field=e.field or "name", limit=MAX_DOCUMENT_NAME_LENGTH
            ) from e

        if len(cmd.content) > MAX_UPLOAD_SIZE:
            raise UploadTooLargeError(limit=MAX_UPLOAD_SIZE, actual=len(cmd.content))

        owner = OwnerSubject(cmd.owner)
        document = Document.create(DocumentId.new(), owner, name, mime_type)

        with self.uow:
            self.owner_scope.bind(owner)
            # Holds the new document, by its id, until the commit: the worker can take the
            # task before this transaction ends, and its first read waits here.
            self.documents_repo.add(document)
            self.document_sources.put(
                document.id, document.version, SourceFile(mime_type, cmd.content)
            )
            # Last, after the writes: a task is never published for writes that then fail
            # on their own. Published before the commit, it cannot be lost between the two.
            self.indexing_queue.enqueue(document.id, document.version, owner)

        return DocumentView.of(document)
