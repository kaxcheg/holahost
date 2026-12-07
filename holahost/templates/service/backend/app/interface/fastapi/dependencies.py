"""The FastAPI stack's composition of the per-request object graph, over SQLAlchemy.

Its peer is `interface/django/dependencies.py`, which composes the same graph over Django
ORM. The process-wide singletons live in `interface/http/singletons.py`, which both stacks
share, and are re-exported here so a route — and a test overriding one — names every
dependency from this one module. What is defined here is what only this stack has: the
`Engine`, another true singleton (its pool must not be rebuilt per request), and the plain
getters built on it.

Plain getters are deliberately NOT cached — FastAPI's own per-request dependency cache
already guarantees a single shared instance *within* one request's resolution graph, which
is what lets a route's `uow` and an adapter factory's closed-over `uow` be the same object.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, build_engine
from sqlalchemy import Engine

from interface.http.singletons import get_auth_config, get_rate_limiter, get_settings

__all__ = [
    "get_auth_config",
    "get_engine",
    "get_rate_limiter",
    "get_settings",
    "get_uow",
]


@lru_cache
def get_engine() -> Engine:
    # A service whose schema needs a per-connection codec (pgvector, say) wraps this in its
    # own `infrastructure/db/sqlalchemy/engine.py` and passes `on_connect=`.
    return build_engine(get_settings().database_url.get_secret_value())


def get_uow(engine: Annotated[Engine, Depends(get_engine)]) -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork(engine)
