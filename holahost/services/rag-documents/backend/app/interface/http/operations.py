"""The service's five operations, as either web stack runs them.

What a route does once the framework has handed it its inputs — build the use case, run
it, write the completion event — is the same work whichever framework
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
from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.uow import UnitOfWork
from application.ports.vector import VectorSearch
from application.use_cases.create_document import CreateDocumentUseCase
from application.use_cases.delete_document import DeleteDocumentUseCase
from application.use_cases.get_document import GetDocumentUseCase
from application.use_cases.replace_document import ReplaceDocumentUseCase
from application.use_cases.search_document import SearchDocumentUseCase
from config.logging import log_event
from config.settings import Settings
from interface.http.mime_sniffer import sniff_mime_type


def _log_success(
    scope: Scope,
    token: TokenContext,
    route: str,
    *,
    document_id: str | None = None,
    hits: int | None = None,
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
        hits=hits,
        top_score=top_score,
    )


def create_document(
    scope: Scope,
    token: TokenContext,
    *,
    content: bytes,
    filename: str | None,
    name: str,
    documents_repo: DocumentsRepo,
    document_sources: DocumentSources,
    indexing_queue: IndexingQueue,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> DocumentView:
    """Accept an uploaded file as a new document of the caller's, and queue its indexing.

    The completion event says the upload was *accepted*, and how long that took; what
    became of it is the task's own line (`interface/worker/`), with this request's id.
    """
    mime_type = sniff_mime_type(content, filename)
    use_case = CreateDocumentUseCase(
        documents_repo=documents_repo,
        document_sources=document_sources,
        indexing_queue=indexing_queue,
        owner_scope=owner_scope,
        uow=uow,
    )
    view = use_case.execute(
        CreateDocumentCmd(owner=token.subject, name=name, content=content, mime_type=mime_type)
    )
    _log_success(scope, token, "POST /documents", document_id=view.document_id)
    return view


def replace_document(
    scope: Scope,
    token: TokenContext,
    *,
    document_id: str,
    content: bytes,
    filename: str | None,
    name: str | None,
    documents_repo: DocumentsRepo,
    document_sources: DocumentSources,
    indexing_queue: IndexingQueue,
    owner_scope: OwnerScope,
    uow: UnitOfWork,
) -> DocumentView:
    """Accept a new upload of a document, and its name if one is given, keeping its id;
    queue the upload's indexing."""
    mime_type = sniff_mime_type(content, filename)
    use_case = ReplaceDocumentUseCase(
        documents_repo=documents_repo,
        document_sources=document_sources,
        indexing_queue=indexing_queue,
        owner_scope=owner_scope,
        uow=uow,
    )
    view = use_case.execute(
        ReplaceDocumentCmd(
            document_id=document_id,
            owner=token.subject,
            content=content,
            mime_type=mime_type,
            name=name,
        )
    )
    _log_success(scope, token, "PUT /documents/{id}", document_id=view.document_id)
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
