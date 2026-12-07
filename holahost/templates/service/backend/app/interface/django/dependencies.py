"""The Django stack's composition of the per-request object graph, over Django ORM.

Its peer is `interface/fastapi/dependencies.py`, which composes the same graph over
SQLAlchemy. The process-wide singletons are the same objects — re-exported from
`interface/http/singletons.py`, which both stacks share — and what is defined here is what
only this stack has: the unit of work on Django's connection, and the storage adapters
reading through it.

Plain functions, called by a view as `dependencies.<name>()`: DRF has no dependency graph
to resolve them through. Always through the module, never imported by name, so that a test
can put a fake in a dependency's place.
"""

from __future__ import annotations

from holahost_django import DjangoUnitOfWork

from interface.http.singletons import get_auth_config, get_rate_limiter, get_settings

__all__ = [
    "get_auth_config",
    "get_rate_limiter",
    "get_settings",
    "get_uow",
]


def get_uow() -> DjangoUnitOfWork:
    # One transaction on the request thread's connection. A view builds it once and hands
    # the same object to every adapter of the request, which is what FastAPI's per-request
    # dependency cache does for its stack.
    return DjangoUnitOfWork()
