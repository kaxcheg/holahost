"""`rag-documents`: upload, read, search and delete a document.

The tool does not look inside the file: it sends the bytes and the file's name, and the service
parses, chunks and embeds. A document's owner is the token's subject — nothing here names one.

An upload — a create or a replace — is accepted at once and indexed afterwards: its answer is the
document with its status `pending`, and reading the document is how a caller learns the outcome.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from guest_reply.clients.http import ServiceCaller
from guest_reply.errors import GuestReplyError, RequestRejectedError, UnexpectedResponseError

API_BASE = "/api/rag-documents"

READ_TIMEOUT = 10.0
"""Every call here, in seconds: headroom over the service's budgets for a search and for accepting
an upload. An upload no longer waits for its indexing, so no call needs longer."""

_SERVICES_FAULTS = frozenset({"InternalError", "IndexingAttemptsExhaustedError"})
"""The failures that are the service's, not the file's: an upload of the same file may succeed."""


class UploadFailure(BaseModel):
    """Why the service could not index an upload: its code and details — it sends no message."""

    model_config = ConfigDict(frozen=True)

    code: str
    details: dict[str, object]

    def error(self) -> GuestReplyError:
        """The failure as the error it amounts to, arriving later than the upload's answer: a
        refusal of the file itself, or the service's own fault. The code is the service's, not
        renamed."""
        if self.code in _SERVICES_FAULTS:
            return UnexpectedResponseError(
                "the documents service failed to index the upload, through no fault of the "
                "file's — try again later",
                code=self.code,
                details=self.details,
            )
        return RequestRejectedError(
            "the documents service could not index the file", code=self.code, details=self.details
        )


class Document(BaseModel):
    """A document as the service reports it.

    `status` and `failure` are about the last upload; `chunk_count` is what a search serves — the
    previous content's while a replacement is pending or after it failed.
    """

    model_config = ConfigDict(frozen=True)

    document_id: str
    chunk_count: int
    status: Literal["pending", "indexed", "failed"]
    failure: UploadFailure | None

    @model_validator(mode="after")
    def _failure_comes_with_failed(self) -> Self:
        # A `failed` without its reason would be printed as a success: refused as off-contract.
        if (self.status == "failed") != (self.failure is not None):
            raise ValueError("a failure comes with the status failed, and only with it")
        return self


class Chunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    chunk_id: str
    text: str
    page: int | None
    score: float


class _SearchResult(BaseModel):
    chunks: list[Chunk]


class DocumentsClient:
    """The documents service. Every method is one call; each raises what `ServiceCaller` does."""

    def __init__(self, caller: ServiceCaller) -> None:
        self._caller = caller

    def create(self, content: bytes, *, filename: str, name: str) -> Document:
        """A new document from a file's bytes, accepted and not yet indexed.

        :raises RequestRejectedError: the service refused the file itself — its format, its size.
        :raises ServiceUnreachableError: also when the service cannot queue the upload (`503`);
            nothing was stored.
        """
        return self._caller.fetch(
            Document,
            "POST",
            "/documents",
            read_timeout=READ_TIMEOUT,
            data={"name": name},
            files={"file": (filename, content)},
        )

    def replace(
        self, document_id: str, content: bytes, *, filename: str, name: str | None
    ) -> Document:
        """Replace a document's content in one call, atomically on the service's side; the id
        stays. Without `name` the service keeps the previous one. Until the new content is
        indexed, the previous one is what a search serves.

        :raises DocumentNotFoundError: no such document, or another subject's.
        :raises RequestRejectedError: as `create`; the previous version stays in place.
        :raises ServiceUnreachableError: as `create`.
        """
        return self._caller.fetch(
            Document,
            "PUT",
            f"/documents/{document_id}",
            read_timeout=READ_TIMEOUT,
            data={} if name is None else {"name": name},
            files={"file": (filename, content)},
        )

    def get(self, document_id: str) -> Document:
        """The document as it is now — how its last upload's indexing is followed.

        :raises DocumentNotFoundError: no such document, or another subject's.
        """
        return self._caller.fetch(
            Document, "GET", f"/documents/{document_id}", read_timeout=READ_TIMEOUT
        )

    def search(self, document_id: str, query: str) -> list[Chunk]:
        """The chunks relevant to `query`, best first — empty when none clears the service's
        similarity threshold.

        :raises DocumentNotFoundError: no such document, or another subject's.
        :raises RequestRejectedError: also when nothing of the document is indexed yet
            (`DocumentNotReadyError`).
        """
        result = self._caller.fetch(
            _SearchResult,
            "POST",
            f"/documents/{document_id}/search",
            read_timeout=READ_TIMEOUT,
            json={"query": query},
        )
        return result.chunks

    def delete(self, document_id: str) -> None:
        """Delete a document and its chunks.

        :raises DocumentNotFoundError: no such document, or another subject's.
        """
        self._caller.send("DELETE", f"/documents/{document_id}", read_timeout=READ_TIMEOUT)
