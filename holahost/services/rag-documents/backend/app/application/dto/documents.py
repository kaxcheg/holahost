"""Commands and views for create/replace/read of a document."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from domain.entities.document import Document
from domain.value_objects.indexing_failure import IndexingFailure


@dataclass(frozen=True)
class CreateDocumentCmd:
    """Command for POST /api/rag-documents/documents.

    ``mime_type`` is the content-sniffed MIME type, not the client's declared
    Content-Type header — sniffing happens in the interface layer before this command
    is constructed.
    """

    owner: str
    name: str
    content: bytes
    mime_type: str


@dataclass(frozen=True)
class ReplaceDocumentCmd:
    """Command for PUT /api/rag-documents/documents/{id}."""

    document_id: str
    owner: str
    content: bytes
    mime_type: str
    name: str | None = None


@dataclass(frozen=True)
class GetDocumentCmd:
    """Command for GET /api/rag-documents/documents/{id}."""

    document_id: str
    owner: str


@dataclass(frozen=True)
class DeleteDocumentCmd:
    """Command for DELETE /api/rag-documents/documents/{id}."""

    document_id: str
    owner: str


JsonScalar = str | int | float | bool | None


@dataclass(frozen=True)
class FailureView:
    """Why an upload ended `failed`: an identity and that identity's `details`, as an
    error would carry them on the wire — without a message, which is for a human reading
    a response by hand, while a failure is read by a program that polls."""

    code: str
    details: dict[str, JsonScalar]

    @classmethod
    def of(cls, failure: IndexingFailure) -> FailureView:
        return cls(code=failure.code, details=dict(failure.details))


@dataclass(frozen=True)
class DocumentView:
    """The one representation of a document — shared by create, replace, and read:
    only the response code differs, never the response shape.

    It says two things, which a caller must not read as one: `status` and `failure`
    describe the **last upload**; `mime_type`, `chunk_count` and `updated_at` describe
    **what a search serves**.
    """

    document_id: str
    name: str
    mime_type: str
    chunk_count: int
    status: str
    failure: FailureView | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, document: Document) -> DocumentView:
        """Build the view from a domain ``Document`` entity."""
        return cls(
            document_id=str(document.id),
            name=document.name.value,
            mime_type=document.mime_type.value,
            chunk_count=document.chunk_count,
            status=document.status.value,
            failure=FailureView.of(document.failure) if document.failure is not None else None,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )
