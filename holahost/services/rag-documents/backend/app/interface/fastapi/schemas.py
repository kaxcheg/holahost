"""Pydantic request/response models — this service's wire shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from application.dto.documents import DocumentView
from application.dto.search import SearchResult
from domain.value_objects.document_status import DocumentStatus
from interface.fastapi.error_schemas import UploadFailure


class DocumentResponse(BaseModel):
    """The one document representation shared by create, replace, and read.

    It says two things, and a caller must not read one as the other: `status` and
    `failure` are about the last upload; `mime_type`, `chunk_count` and `updated_at` about
    the content a search serves.
    """

    document_id: str
    name: str
    mime_type: str = Field(
        description="The format of the content a search serves; until something is "
        "indexed, the first upload's."
    )
    chunk_count: int = Field(
        description="The chunks a search serves. 0 until the first upload is indexed."
    )
    # The domain's members rather than their values written again: published as the same
    # inline `enum` of strings, and a member renamed in the domain fails the type check here.
    # Not `DocumentStatus` itself, which would publish the domain's docstring as a component.
    status: Literal[DocumentStatus.PENDING, DocumentStatus.INDEXED, DocumentStatus.FAILED] = Field(
        description="The last upload's. `pending`: read the document again, no more often "
        "than every 1 s doubling to 10 s, until it is `indexed` or `failed`."
    )
    failure: UploadFailure | None = Field(
        description="Why the last upload failed: `null` unless `status` is `failed`."
    )
    created_at: datetime
    updated_at: datetime = Field(
        description="The last time the served content was swapped or the name changed."
    )

    @classmethod
    def from_view(cls, view: DocumentView) -> DocumentResponse:
        return cls.model_validate(
            {
                "document_id": view.document_id,
                "name": view.name,
                "mime_type": view.mime_type,
                "chunk_count": view.chunk_count,
                "status": view.status,
                "failure": (
                    {"code": view.failure.code, "details": view.failure.details}
                    if view.failure is not None
                    else None
                ),
                "created_at": view.created_at,
                "updated_at": view.updated_at,
            }
        )


class SearchRequest(BaseModel):
    """Body of POST .../search. No length or emptiness constraints here, deliberately:
    those are business rules already enforced by `SearchDocumentUseCase`
    (`InvalidPayloadError`), routed through the same envelope as every other
    application error. Declaring them here as well would raise Pydantic's own
    `RequestValidationError` for the value checks too — a different code path, still
    envelope-mapped, for no benefit.
    """

    query: str


class SearchHitResponse(BaseModel):
    chunk_id: str
    text: str
    page: int | None
    score: float


class SearchResponse(BaseModel):
    chunks: list[SearchHitResponse]

    @classmethod
    def from_result(cls, result: SearchResult) -> SearchResponse:
        return cls(
            chunks=[
                SearchHitResponse(chunk_id=h.chunk_id, text=h.text, page=h.page, score=h.score)
                for h in result.hits
            ]
        )


class HealthResponse(BaseModel):
    status: str
