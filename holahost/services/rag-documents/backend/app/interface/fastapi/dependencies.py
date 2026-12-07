"""The FastAPI stack's composition of the per-request object graph, over SQLAlchemy.

Its peer is `interface/django/dependencies.py`, which composes the same graph over Django
ORM. The process-wide singletons live in `interface/http/singletons.py`, which both stacks
share, and are re-exported here so a route — and a test overriding one — names every
dependency from this one module. What is defined here is what only this stack has: the
`Engine`, another true singleton (its pool must not be rebuilt per request), and the plain
getters built on it.

Plain getters are deliberately NOT cached — FastAPI's own per-request dependency cache
already guarantees a single shared instance *within* one request's resolution graph, which
is what lets a route's `uow` field and its `documents_repo_factory`'s closed-over `uow` be
the same object.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import Engine

from application.ports.repos import DocumentsRepoFactory
from application.ports.uow import UnitOfWork
from application.ports.vector import VectorSearchFactory
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.engine import build_engine
from infrastructure.vector.sqlalchemy_vector_search import SqlAlchemyVectorSearch
from interface.http.singletons import (
    get_auth_config,
    get_chunker,
    get_embedding_model,
    get_parser,
    get_rate_limiter,
    get_settings,
)

__all__ = [
    "get_auth_config",
    "get_chunker",
    "get_documents_repo_factory",
    "get_embedding_model",
    "get_engine",
    "get_parser",
    "get_rate_limiter",
    "get_settings",
    "get_uow",
    "get_vector_search_factory",
]


@lru_cache
def get_engine() -> Engine:
    return build_engine(get_settings().database_url.get_secret_value())


def get_uow(engine: Annotated[Engine, Depends(get_engine)]) -> UnitOfWork:
    return SqlAlchemyUnitOfWork(engine)


def get_documents_repo_factory(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> DocumentsRepoFactory:
    return lambda owner: SqlAlchemyDocumentsRepo(uow, owner)


def get_vector_search_factory(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> VectorSearchFactory:
    return lambda owner: SqlAlchemyVectorSearch(uow, owner)
