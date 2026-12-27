"""Commands and results for indexing an upload — the worker's side."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from application.dto.documents import FailureView, JsonScalar


@dataclass(frozen=True)
class IndexDocumentCmd:
    """A task's three values: which upload of which document, on whose behalf."""

    document_id: str
    version: int
    owner: str


class IndexingOutcome(StrEnum):
    """What a run came to."""

    INDEXED = "indexed"
    FAILED = "failed"
    # Nothing to do: the upload was superseded, already finished, or its document is gone.
    SKIPPED = "skipped"


@dataclass(frozen=True)
class IndexingResult:
    """What a run came to, for the task's completion event; nothing reads it back.

    :param attempt: The upload's starts when the run ended — the one this run counted, or
        for a failure the count it was recorded at; `None` when nothing was done.
    :param chunk_count: The chunks the upload was indexed into, when it was.
    :param failure: What the upload ended `failed` with, when it did.
    """

    outcome: IndexingOutcome
    attempt: int | None = None
    chunk_count: int | None = None
    failure: FailureView | None = None


@dataclass(frozen=True)
class FailIndexingCmd:
    """Record that one upload failed, for a reason the indexing could not record itself."""

    document_id: str
    version: int
    owner: str
    code: str
    details: dict[str, JsonScalar]
