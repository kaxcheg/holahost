"""The process-wide objects only the application (`api`) is composed from, whichever web
stack serves it: the rate limiter's counters, the publisher of tasks, the authentication
config. What the worker takes from the process too — the settings, the model, the parser,
the chunker — is `interface/singletons.py`.

None of them knows which stack serves the request — nothing here imports FastAPI, Django or
a database driver — so each stack's own composition (`interface/fastapi/dependencies.py`
over SQLAlchemy, `interface/django/dependencies.py` over Django ORM) adds only what is its
own: the unit of work and the storage adapters.
"""

from __future__ import annotations

from functools import lru_cache

from celery import Celery
from holahost_auth import AuthConfig
from holahost_http import InMemoryRateLimiter, RateLimiter, Scope, request_state

from application.ports.queue import IndexingQueue
from infrastructure.queue.celery_app import build_publisher_app
from infrastructure.queue.indexing_queue import CeleryIndexingQueue
from interface.http.edge import (
    INGEST_BUCKET,
    RATE_LIMIT_WINDOW_SECONDS,
    READ_BUCKET,
    STATUS_BUCKET,
)
from interface.singletons import get_settings


@lru_cache
def get_rate_limiter() -> RateLimiter:
    """Process-wide counters, consulted by `RateLimitMiddleware`.

    Keyed by `(bucket, is_service)` — the ceiling depends both on what the operation
    costs and on what the counter counts. `True` is a service token, whose `sub` is its
    own `client_id`, so one counter covers that whole integration; `False` is an
    exchanged token carrying a real user's `sub`, so the counter is per user.
    """
    settings = get_settings()
    return InMemoryRateLimiter(
        cap_by_bucket={
            (INGEST_BUCKET, False): settings.rate_limit_user_ingest,
            (READ_BUCKET, False): settings.rate_limit_user_read,
            (STATUS_BUCKET, False): settings.rate_limit_user_status,
            (INGEST_BUCKET, True): settings.rate_limit_service_ingest,
            (READ_BUCKET, True): settings.rate_limit_service_read,
            (STATUS_BUCKET, True): settings.rate_limit_service_status,
        },
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )


@lru_cache
def get_task_app() -> Celery:
    """The process's one Celery application, for publishing: its producer pool holds the
    broker connections every request's publish borrows. Connects nothing until the first
    upload — the application starts and serves with the broker away."""
    return build_publisher_app(get_settings().broker_url)


def indexing_queue_for(scope: Scope) -> IndexingQueue:
    """The `IndexingQueue` for one request: built per request so the request's id rides
    along with its task, around the process's one Celery application. Both stacks build it
    from their request's ASGI scope, where the edge left the id."""
    return CeleryIndexingQueue(get_task_app(), request_id=request_state(scope).get("request_id"))


def get_auth_config() -> AuthConfig:
    """Validation config for `HolahostAuthMiddleware`.

    Built with no arguments: `AuthConfig` reads its own five variables from the
    environment, and their names are a platform contract rather than this service's
    choice — so there is nothing here to map and nothing to keep in step.

    Read once, where a stack builds its edge, not per request: middleware is constructed
    at app-build time, so there is nothing to resolve it through and nothing to cache.
    """
    return AuthConfig()
