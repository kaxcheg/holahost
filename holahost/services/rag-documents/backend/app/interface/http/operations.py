"""The service's five operations, as either web stack runs them.

What a route does once the framework has handed it its inputs — build the use case, run
it, time its stages, write the completion event — is the same work whichever framework
did the handing. It lives here once, so that the FastAPI routes
(`interface/fastapi/router.py`) and the Django REST Framework views
(`interface/django/views.py`) differ only in what is genuinely a framework's: how a request
is parsed and how an answer is shaped. Two copies would be two services that happen to
share a schema.

`scope` is the request's ASGI scope throughout, where the edge left the request id and the
timer. It is the one description of a request both frameworks have, and each passes its own
request's.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager

from holahost_auth import TokenContext
from holahost_http import Scope, request_state

from application.dto.documents import (
    CreateDocumentCmd,
    DeleteDocumentCmd,
    DocumentView,
    GetDocumentCmd,
    ReplaceDocumentCmd,
)
from application.dto.search import SearchCmd, SearchResult
from application.ports.embedding import EmbeddingModel
from application.ports.ingestion import FileParser, TextChunker, TextFragment
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.uow import UnitOfWork
from application.ports.vector import VectorSearch
from application.use_cases.create_document import CreateDocumentUseCase
from application.use_cases.delete_document import DeleteDocumentUseCase
from application.use_cases.get_document import GetDocumentUseCase
from application.use_cases.replace_document import ReplaceDocumentUseCase
from application.use_cases.search_document import SearchDocumentUseCase
from config.logging import log_event
from config.settings import Settings
from domain.value_objects.embedding import Embedding
from domain.value_objects.mime_type import MimeType
from interface.http.mime_sniffer import sniff_mime_type


class _StageTimer:
    """Per-stage wall clock for one ingest, for `op_completed.stage_ms`.

    Both ingest use cases run the same four stages, each with its own failure mode — a
    slow parse (a big scanned PDF), a slow embed (model contention), a slow persist (lock
    wait) — which one `duration_ms` for the whole request cannot tell apart.

    Measured in the interface layer rather than inside the use cases: the stages are ports
    the use case calls, so timing them observes the composition rather than the business
    logic.
    """

    def __init__(self) -> None:
        self._stages: dict[str, float] = {}

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        start = time.monotonic()
        try:
            yield
        finally:
            self._stages[name] = round((time.monotonic() - start) * 1000, 3)

    def as_dict(self) -> dict[str, float] | None:
        return dict(self._stages) if self._stages else None

    def record_remainder(self, total_seconds: float) -> None:
        """Book whatever the timed stages did not account for as `persist`.

        The database work happens inside the use case's transactions, which the
        composition root has no port to wrap, so it is measured by subtraction. It also
        carries the ownership pre-check and the use case's arithmetic, both negligible
        beside a lock wait or a bulk insert. Recorded last, so the four numbers sum to
        `duration_ms`.
        """
        accounted = sum(self._stages.values())
        self._stages["persist"] = round(max(total_seconds * 1000 - accounted, 0.0), 3)


class _TimedParser:
    """Times `FileParser.parse` without the use case knowing it is being watched."""

    def __init__(self, inner: FileParser, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def parse(self, content: bytes, mime_type: MimeType) -> list[TextFragment]:
        with self._timer.stage("parse"):
            return self._inner.parse(content, mime_type)


class _TimedChunker:
    """Times `TextChunker.split`."""

    def __init__(self, inner: TextChunker, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def split(self, fragments: list[TextFragment]) -> list[TextFragment]:
        with self._timer.stage("chunk"):
            return self._inner.split(fragments)


class _TimedEmbedder:
    """Times `EmbeddingModel.embed_texts`; `embed_query` is not an ingest stage."""

    def __init__(self, inner: EmbeddingModel, timer: _StageTimer) -> None:
        self._inner = inner
        self._timer = timer

    def embed_texts(self, texts: list[str]) -> list[Embedding]:
        with self._timer.stage("embed"):
            return self._inner.embed_texts(texts)

    def embed_query(self, text: str) -> Embedding:
        return self._inner.embed_query(text)


def _log_success(
    scope: Scope,
    token: TokenContext,
    route: str,
    *,
    document_id: str | None = None,
    chunk_count: int | None = None,
    hits: int | None = None,
    stage_ms: dict[str, float] | None = None,
    top_score: float | None = None,
) -> None:
    # Literal keyword arguments, not a `**dict` splat: mypy rejects splatting a
    # `dict[str, object]` past `log_event`'s keyword-only `level: int`.
    state = request_state(scope)
    log_event(
        "op_completed",
        route=route,
        outcome="success",
        duration_ms=(time.monotonic() - state["start_time"]) * 1000,
        request_id=state["request_id"],
        client_id=token.client_id,
        sub=token.subject,
        document_id=document_id,
        chunk_count=chunk_count,
        hits=hits,
        stage_ms=stage_ms,
        top_score=top_score,
    )


def create_document(
    scope: Scope,
    token: TokenContext,
    *,
    content: bytes,
    filename: str | None,
    name: str,
    parser: FileParser,
    chunker: TextChunker,
    embedder: EmbeddingModel,
    documents_repo: DocumentsRepo,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> DocumentView:
    """Ingest an uploaded file as a new document of the caller's."""
    mime_type = sniff_mime_type(content, filename)
    timer = _StageTimer()
    use_case = CreateDocumentUseCase(
        _TimedParser(parser, timer),
        _TimedChunker(chunker, timer),
        _TimedEmbedder(embedder, timer),
        documents_repo=documents_repo,
        owner_scope=owner_scope,
        uow=uow,
    )
    started = time.monotonic()
    view = use_case.execute(
        CreateDocumentCmd(owner=token.subject, name=name, content=content, mime_type=mime_type)
    )
    timer.record_remainder(time.monotonic() - started)
    _log_success(
        scope,
        token,
        "POST /documents",
        document_id=view.document_id,
        chunk_count=view.chunk_count,
        stage_ms=timer.as_dict(),
    )
    return view


def replace_document(
    scope: Scope,
    token: TokenContext,
    *,
    document_id: str,
    content: bytes,
    filename: str | None,
    name: str | None,
    parser: FileParser,
    chunker: TextChunker,
    embedder: EmbeddingModel,
    documents_repo: DocumentsRepo,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> DocumentView:
    """Replace a document's content, and its name if one is given, keeping its id."""
    mime_type = sniff_mime_type(content, filename)
    timer = _StageTimer()
    use_case = ReplaceDocumentUseCase(
        _TimedParser(parser, timer),
        _TimedChunker(chunker, timer),
        _TimedEmbedder(embedder, timer),
        documents_repo=documents_repo,
        owner_scope=owner_scope,
        uow=uow,
    )
    started = time.monotonic()
    view = use_case.execute(
        ReplaceDocumentCmd(
            document_id=document_id,
            owner=token.subject,
            content=content,
            mime_type=mime_type,
            name=name,
        )
    )
    timer.record_remainder(time.monotonic() - started)
    _log_success(
        scope,
        token,
        "PUT /documents/{id}",
        document_id=view.document_id,
        chunk_count=view.chunk_count,
        stage_ms=timer.as_dict(),
    )
    return view


def search_document(
    scope: Scope,
    token: TokenContext,
    *,
    document_id: str,
    query: str,
    documents_repo: DocumentsRepo,
    vector_search: VectorSearch,
    embedder: EmbeddingModel,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
    settings: Settings,
) -> SearchResult:
    """Find the chunks of one document closest to a query."""
    # The three search knobs reach the use case from here and nowhere else: the
    # application layer must not import `Settings`.
    use_case = SearchDocumentUseCase(
        documents_repo=documents_repo,
        embedder=embedder,
        vector_search=vector_search,
        owner_scope=owner_scope,
        uow=uow,
        top_k=settings.search_top_k,
        similarity_threshold=settings.similarity_threshold,
        max_query_length=settings.max_query_length,
    )
    result = use_case.execute(SearchCmd(document_id=document_id, owner=token.subject, query=query))
    _log_success(
        scope,
        token,
        "POST /documents/{id}/search",
        document_id=document_id,
        hits=len(result.hits),
        # The best match, not an average: what a search log has to answer is whether the
        # top hit cleared the bar, which is what `SIMILARITY_THRESHOLD` is calibrated
        # against. `None` on an empty result — itself the signal that nothing cleared it.
        top_score=result.hits[0].score if result.hits else None,
    )
    return result


def get_document(
    scope: Scope,
    token: TokenContext,
    *,
    document_id: str,
    documents_repo: DocumentsRepo,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> DocumentView:
    """Read one of the caller's documents."""
    use_case = GetDocumentUseCase(documents_repo=documents_repo, owner_scope=owner_scope, uow=uow)
    view = use_case.execute(GetDocumentCmd(document_id=document_id, owner=token.subject))
    _log_success(scope, token, "GET /documents/{id}", document_id=view.document_id)
    return view


def delete_document(
    scope: Scope,
    token: TokenContext,
    *,
    document_id: str,
    documents_repo: DocumentsRepo,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> None:
    """Delete one of the caller's documents, with its chunks."""
    use_case = DeleteDocumentUseCase(
        documents_repo=documents_repo, owner_scope=owner_scope, uow=uow
    )
    use_case.execute(DeleteDocumentCmd(document_id=document_id, owner=token.subject))
    _log_success(scope, token, "DELETE /documents/{id}", document_id=document_id)
