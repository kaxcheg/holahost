"""The indexing task: one run of `IndexDocumentUseCase` over one upload.

What a route is to a request, this is to a run — build the use case, run it, time its
stages, write the completion event — and what a route leaves to the error handler besides:
a refusal the run raised is recorded on the upload (`FailIndexingUseCase`), and so is what
nobody foresaw, as `InternalError`.

One kind of failure leaves it as an exception: a database that is away
(`RETRIED_FAILURES`), for Celery to retry the task whole (`interface/worker/app.py`) —
after the task's own line about it, since Celery's is not let through. Anything else that
escaped Celery would log in a format of its own, past the log allowlist.

Neither stack's: the storage a run writes through arrives as `RunStorage`, composed by the
worker's entry point for its stack.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

from holahost_http import INTERNAL_ERROR_CODE

from application.dto.documents import JsonScalar
from application.dto.indexing import (
    FailIndexingCmd,
    IndexDocumentCmd,
    IndexingOutcome,
    IndexingResult,
)
from application.exceptions import UPLOAD_FAILURES
from application.ports.embedding import EmbeddingModel
from application.ports.exceptions import ConcurrentUpdateError, StorageUnavailableError
from application.ports.ingestion import FileParser, TextChunker, TextFragment
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.uow import UnitOfWork
from application.use_cases.fail_indexing import FailIndexingUseCase
from application.use_cases.index_document import IndexDocumentUseCase
from config.logging import log_event
from domain.value_objects.embedding import Embedding
from domain.value_objects.mime_type import MimeType

TASK_ROUTE = "TASK index_document"
"""The `route` of a run's line, whatever its outcome — a task has no path to resolve, so
for tasks the outcome is read from `outcome`."""

RETRIED_FAILURES: tuple[type[Exception], ...] = (StorageUnavailableError, ConcurrentUpdateError)
"""A database that is away: the transaction was rolled back, nothing of it was written, and
the same task can succeed later. Retried whole by Celery; never recorded on the upload."""

# The failures that are the service's to answer for; every other failure is the file's.
_SERVICE_FAILURES = frozenset({"IndexingAttemptsExhaustedError", INTERNAL_ERROR_CODE})


@dataclass(frozen=True)
class RunStorage:
    """What one run writes through, composed by the worker's stack: one unit of work, and
    the owner scope and the two stores built on it."""

    uow: UnitOfWork
    owner_scope: OwnerScope
    documents_repo: DocumentsRepo
    document_sources: DocumentSources


def index_document(
    *,
    document_id: str,
    version: int,
    owner: str,
    request_id: str | None,
    accepted_at: float | None,
    redriven: bool,
    storage: RunStorage,
    parser: FileParser,
    chunker: TextChunker,
    embedder: EmbeddingModel,
) -> None:
    """Run the indexing of upload `version` of `document_id`, record a failure it came to,
    and write what it came to.

    :param accepted_at: When the upload was accepted, in seconds since the epoch — the
        line's `since_accepted_ms` is measured from it. `None` for a message that does not
        say.
    :param redriven: The task was moved back from the dead-letter queue: its upload was
        counted when it was dead-lettered, and the line says so for it not to be counted
        twice.

    :raises StorageUnavailableError, ConcurrentUpdateError: the database is away — from
        the run or from recording its failure — for Celery to retry the task whole.

    Raises no other `Exception`: what nobody foresaw is recorded as `InternalError`, and if
    even that fails, the line says so. A `BaseException` — the process being shut down —
    goes through: the broker delivers the task again.
    """
    started = time.monotonic()
    timer = _StageTimer()
    run = IndexDocumentUseCase(
        parser=_TimedParser(parser, timer),
        chunker=_TimedChunker(chunker, timer),
        embedder=_TimedEmbedder(embedder, timer),
        documents_repo=storage.documents_repo,
        document_sources=storage.document_sources,
        owner_scope=storage.owner_scope,
        uow=storage.uow,
    )
    fail = FailIndexingUseCase(
        documents_repo=storage.documents_repo,
        document_sources=storage.document_sources,
        owner_scope=storage.owner_scope,
        uow=storage.uow,
    )
    line = _Line(
        document_id=document_id,
        version=version,
        owner=owner,
        request_id=request_id,
        accepted_at=accepted_at,
        redriven=redriven,
    )

    def failure(code: str, details: Mapping[str, object]) -> FailIndexingCmd:
        return FailIndexingCmd(
            document_id=document_id,
            version=version,
            owner=owner,
            code=code,
            details=cast(dict[str, JsonScalar], dict(details)),
        )

    try:
        try:
            result = run.execute(
                IndexDocumentCmd(document_id=document_id, version=version, owner=owner)
            )
        except UPLOAD_FAILURES as refusal:
            result = fail.execute(failure(refusal.code, refusal.details_dict()))
    except RETRIED_FAILURES as away:
        line.write(type(away).__name__, started, error_reason=_reason(away))
        raise
    except Exception as unforeseen:
        reason = _reason(unforeseen)
        recorded: IndexingResult | None = None
        try:
            recorded = fail.execute(failure(INTERNAL_ERROR_CODE, {}))
        except RETRIED_FAILURES as away:
            line.write(type(away).__name__, started, error_reason=f"{reason}; {_reason(away)}")
            raise
        except Exception as unrecorded:
            reason += f"; recording it failed: {_reason(unrecorded)}"
        # What became of the upload: `failed` with `InternalError` — or nothing, when a newer
        # upload superseded it or its document is gone, and then the line says `skipped`.
        # Either way the defect is the service's, so the line is an error.
        outcome = INTERNAL_ERROR_CODE if recorded is None else _outcome(recorded)
        line.write(outcome, started, result=recorded, error_reason=reason, level=logging.ERROR)
        return

    timer.record_remainder(time.monotonic() - started)
    line.write(_outcome(result), started, result=result, stage_ms=timer.as_dict())


def _reason(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _level_of(outcome: str) -> int:
    if outcome in {"success", "skipped"}:
        return logging.INFO
    if outcome in _SERVICE_FAILURES:
        return logging.ERROR
    return logging.WARNING


def _outcome(result: IndexingResult) -> str:
    if result.outcome is IndexingOutcome.INDEXED:
        return "success"
    if result.outcome is IndexingOutcome.SKIPPED or result.failure is None:
        return "skipped"
    return result.failure.code


@dataclass(frozen=True)
class _Line:
    document_id: str
    version: int
    owner: str
    request_id: str | None
    accepted_at: float | None
    redriven: bool

    def write(
        self,
        outcome: str,
        started: float,
        *,
        result: IndexingResult | None = None,
        stage_ms: dict[str, float] | None = None,
        error_reason: str | None = None,
        level: int | None = None,
    ) -> None:
        log_event(
            "op_completed",
            level=_level_of(outcome) if level is None else level,
            route=TASK_ROUTE,
            outcome=outcome,
            duration_ms=(time.monotonic() - started) * 1000,
            # Wall clock, as the publisher's stamp is: the time since the upload was
            # accepted — its wait in the queue and every earlier run included.
            since_accepted_ms=(
                (time.time() - self.accepted_at) * 1000 if self.accepted_at is not None else None
            ),
            redriven=self.redriven,
            request_id=self.request_id,
            sub=self.owner,
            document_id=self.document_id,
            version=self.version,
            attempt=result.attempt if result is not None else None,
            chunk_count=result.chunk_count if result is not None else None,
            stage_ms=stage_ms,
            error_reason=error_reason,
        )


class _StageTimer:
    """Per-stage wall clock for one run, for `op_completed.stage_ms`.

    The four stages each have their own failure mode — a slow parse (a big scanned PDF), a
    slow embed (a large document), a slow persist (a lock wait, or a slow write of the
    chunks) — which one `duration_ms` cannot tell apart. Measured here rather than
    inside the use case: the stages are ports it calls, so timing them observes the
    composition, not the business logic. A stage called more than once — the embedder, a
    batch at a time — adds up.
    """

    def __init__(self) -> None:
        self._stages: dict[str, float] = {}

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        start = time.monotonic()
        try:
            yield
        finally:
            elapsed = (time.monotonic() - start) * 1000
            self._stages[name] = round(self._stages.get(name, 0.0) + elapsed, 3)

    def as_dict(self) -> dict[str, float]:
        return dict(self._stages)

    def record_remainder(self, total_seconds: float) -> None:
        """Book whatever the timed stages did not account for as `persist`: the database
        work happens inside the use case's transactions, which nothing here can wrap, so it
        is measured by subtraction. Recorded last, so the stages sum to `duration_ms`."""
        accounted = sum(self._stages.values())
        self._stages["persist"] = round(max(total_seconds * 1000 - accounted, 0.0), 3)


class _TimedParser:
    def __init__(self, inner: FileParser, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def parse(self, content: bytes, mime_type: MimeType) -> list[TextFragment]:
        with self._timer.stage("parse"):
            return self._inner.parse(content, mime_type)


class _TimedChunker:
    def __init__(self, inner: TextChunker, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def split(self, fragments: list[TextFragment]) -> list[TextFragment]:
        with self._timer.stage("chunk"):
            return self._inner.split(fragments)


class _TimedEmbedder:
    def __init__(self, inner: EmbeddingModel, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def embed_texts(self, texts: list[str]) -> list[Embedding]:
        with self._timer.stage("embed"):
            return self._inner.embed_texts(texts)

    def embed_query(self, text: str) -> Embedding:
        return self._inner.embed_query(text)
