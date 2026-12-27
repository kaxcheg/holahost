"""The FastAPI stack's composition of the per-request object graph, over SQLAlchemy.

Its peer is `interface/django/dependencies.py`, which composes the same graph over Django
ORM. The process-wide singletons live in `interface/singletons.py` and
`interface/http/singletons.py`, which both stacks share, and are re-exported here so a
route — and a test overriding one — names every
dependency from this one module. What is defined here is what only this stack has: the
`Engine`, another true singleton (its pool must not be rebuilt per request), and the plain
getters built on it.

Plain getters are deliberately NOT cached — FastAPI's own per-request dependency cache
already guarantees a single shared instance *within* one request's resolution graph, which
is what makes a route's `uow` and the one its owner scope, its repository and its vector
search were each built on the same object — one transaction for all of them.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import Engine

from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.vector import VectorSearch
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.engine import build_engine
from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope
from infrastructure.vector.sqlalchemy_vector_search import SqlAlchemyVectorSearch
from interface.http.singletons import get_auth_config, get_rate_limiter, indexing_queue_for
from interface.singletons import get_embedding_model, get_settings

__all__ = [
    "get_auth_config",
    "get_document_sources",
    "get_documents_repo",
    "get_embedding_model",
    "get_engine",
    "get_indexing_queue",
    "get_owner_scope",
    "get_rate_limiter",
    "get_settings",
    "get_uow",
    "get_vector_search",
]


@lru_cache
def get_engine() -> Engine:
    return build_engine(get_settings().database_url.get_secret_value())


def get_uow(engine: Annotated[Engine, Depends(get_engine)]) -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork(engine)


# The four below are annotated with the port each returns, not the adapter: that is where
# mypy checks the adapter against its protocol.


def get_owner_scope(uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)]) -> OwnerScope:
    return SqlAlchemyOwnerScope(uow)


def get_documents_repo(uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)]) -> DocumentsRepo:
    return SqlAlchemyDocumentsRepo(uow)


def get_document_sources(
    uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)],
) -> DocumentSources:
    return SqlAlchemyDocumentSources(uow)


def get_vector_search(uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)]) -> VectorSearch:
    return SqlAlchemyVectorSearch(uow)


def get_indexing_queue(request: Request) -> IndexingQueue:
    """Per request, so the request's id rides along with its task; neither stack's own —
    the same adapter for both (`interface.http.singletons.indexing_queue_for`)."""
    return indexing_queue_for(request.scope)
