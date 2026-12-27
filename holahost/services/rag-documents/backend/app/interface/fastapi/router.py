"""Document routes: create, replace, search, read and delete — the FastAPI binding. Its
peer is `interface/django/views.py`.

What each route *does* is in `interface/http/operations.py`, which both stacks call. What
is here is FastAPI's own half: the dependency graph that supplies a route's collaborators,
the multipart and path parameters, and the response models.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Security, UploadFile
from holahost_auth import TokenContext
from holahost_fastapi import bearer_scheme, current_token

from application.ports.embedding import EmbeddingModel
from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.uow import UnitOfWork
from application.ports.vector import VectorSearch
from config.settings import Settings
from interface.fastapi.dependencies import (
    get_document_sources,
    get_documents_repo,
    get_embedding_model,
    get_indexing_queue,
    get_owner_scope,
    get_settings,
    get_uow,
    get_vector_search,
)
from interface.fastapi.error_schemas import (
    INGEST_RESPONSES,
    READ_RESPONSES,
    REPLACE_RESPONSES,
    SEARCH_RESPONSES,
)
from interface.fastapi.schemas import DocumentResponse, SearchRequest, SearchResponse
from interface.http import operations

_bearer = bearer_scheme(
    "Platform-issued JWT, validated against the configured JWKS. Its `sub` is the "
    "owner every document is scoped to — another subject's document is answered "
    "404, never 403."
)


# Prefix is relative to the service's base path, applied once for every router by
# `interface/fastapi/app.py`. The bearer dependency is a declaration, not behaviour: the
# schema generator reads only the route signature, so a middleware-enforced requirement
# has to be stated here or it is absent from `docs/openapi.json`.
#
# `X-Request-ID` is required just as strictly and deliberately *not* declared: it is not
# the caller's to send (both entry paths attach it), and publishing it would undo
# `MalformedRequestError`'s muteness by naming the header a caller on the wrong path needs.
router = APIRouter(prefix="/documents", tags=["documents"], dependencies=[Security(_bearer)])


def _read_upload(file: UploadFile) -> bytes:
    """Read the whole upload, then release the multipart parser's own copy of it.

    Sync read — endpoints stay sync `def`, so `file.file` is the way in.

    The release is about *when*: the file is stored as `bytes`, so the copy is
    unavoidable, but FastAPI's form cleanup closes the spool only after the handler
    returns — on the far side of the write and the publish. Until then a descriptor and
    its blocks are pinned per in-flight upload for nothing.

    Safe to close early: nothing downstream touches `file.file` again, and the cleanup's
    own close is a no-op on an already-closed file.
    """
    content = file.file.read()
    file.file.close()
    return content


# 202, not 201 and 200: the upload is accepted and stored, its indexing has not happened
# yet. The caller reads the document until its `status` is `indexed` or `failed`.
@router.post("", status_code=202, response_model=DocumentResponse, responses=INGEST_RESPONSES)
def create_document(
    request: Request,
    file: Annotated[UploadFile, File()],
    name: Annotated[str, Form()],
    token: Annotated[TokenContext, Depends(current_token)],
    documents_repo: Annotated[DocumentsRepo, Depends(get_documents_repo)],
    document_sources: Annotated[DocumentSources, Depends(get_document_sources)],
    indexing_queue: Annotated[IndexingQueue, Depends(get_indexing_queue)],
    owner_scope: Annotated[OwnerScope, Depends(get_owner_scope)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> DocumentResponse:
    view = operations.create_document(
        request.scope,
        token,
        content=_read_upload(file),
        filename=file.filename,
        name=name,
        documents_repo=documents_repo,
        document_sources=document_sources,
        indexing_queue=indexing_queue,
        owner_scope=owner_scope,
        uow=uow,
    )
    return DocumentResponse.from_view(view)


@router.put(
    "/{document_id}", status_code=202, response_model=DocumentResponse, responses=REPLACE_RESPONSES
)
def replace_document(
    request: Request,
    document_id: uuid.UUID,
    file: Annotated[UploadFile, File()],
    token: Annotated[TokenContext, Depends(current_token)],
    documents_repo: Annotated[DocumentsRepo, Depends(get_documents_repo)],
    document_sources: Annotated[DocumentSources, Depends(get_document_sources)],
    indexing_queue: Annotated[IndexingQueue, Depends(get_indexing_queue)],
    owner_scope: Annotated[OwnerScope, Depends(get_owner_scope)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    name: Annotated[str | None, Form()] = None,
) -> DocumentResponse:
    view = operations.replace_document(
        request.scope,
        token,
        document_id=str(document_id),
        content=_read_upload(file),
        filename=file.filename,
        name=name,
        documents_repo=documents_repo,
        document_sources=document_sources,
        indexing_queue=indexing_queue,
        owner_scope=owner_scope,
        uow=uow,
    )
    return DocumentResponse.from_view(view)


@router.post("/{document_id}/search", response_model=SearchResponse, responses=SEARCH_RESPONSES)
def search_document(
    request: Request,
    document_id: uuid.UUID,
    body: SearchRequest,
    token: Annotated[TokenContext, Depends(current_token)],
    documents_repo: Annotated[DocumentsRepo, Depends(get_documents_repo)],
    owner_scope: Annotated[OwnerScope, Depends(get_owner_scope)],
    vector_search: Annotated[VectorSearch, Depends(get_vector_search)],
    embedder: Annotated[EmbeddingModel, Depends(get_embedding_model)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SearchResponse:
    result = operations.search_document(
        request.scope,
        token,
        document_id=str(document_id),
        query=body.query,
        documents_repo=documents_repo,
        owner_scope=owner_scope,
        vector_search=vector_search,
        embedder=embedder,
        uow=uow,
        settings=settings,
    )
    return SearchResponse.from_result(result)


@router.get("/{document_id}", response_model=DocumentResponse, responses=READ_RESPONSES)
def get_document(
    request: Request,
    document_id: uuid.UUID,
    token: Annotated[TokenContext, Depends(current_token)],
    documents_repo: Annotated[DocumentsRepo, Depends(get_documents_repo)],
    owner_scope: Annotated[OwnerScope, Depends(get_owner_scope)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> DocumentResponse:
    view = operations.get_document(
        request.scope,
        token,
        document_id=str(document_id),
        documents_repo=documents_repo,
        owner_scope=owner_scope,
        uow=uow,
    )
    return DocumentResponse.from_view(view)


@router.delete("/{document_id}", status_code=204, response_model=None, responses=READ_RESPONSES)
def delete_document(
    request: Request,
    document_id: uuid.UUID,
    token: Annotated[TokenContext, Depends(current_token)],
    documents_repo: Annotated[DocumentsRepo, Depends(get_documents_repo)],
    owner_scope: Annotated[OwnerScope, Depends(get_owner_scope)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> None:
    operations.delete_document(
        request.scope,
        token,
        document_id=str(document_id),
        documents_repo=documents_repo,
        owner_scope=owner_scope,
        uow=uow,
    )
