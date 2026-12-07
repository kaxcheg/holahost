"""The process-wide objects both web stacks are composed from.

`@lru_cache` getters are true process-wide singletons and must not be rebuilt per request:
the validated settings, the rate limiter's counters, anything expensive loaded at startup.
None of them knows which stack serves the request — nothing here imports FastAPI, Django or
a database driver — so each stack's own composition (`interface/fastapi/dependencies.py`
over SQLAlchemy, `interface/django/dependencies.py` over Django ORM) adds only what is its
own: the unit of work and the storage adapters reading through it.

One set of getters rather than one per stack, so that "the rate limiter" is the same object
whichever stack asks, and a startup check made through one of these has checked what the
serving stack will use.
"""

from __future__ import annotations

from functools import lru_cache

from holahost_auth import AuthConfig
from holahost_http import InMemoryRateLimiter, RateLimiter

from config.settings import Settings
from interface.http.edge import RATE_LIMIT_WINDOW_SECONDS


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache
def get_rate_limiter() -> RateLimiter:
    """Process-wide counters, consulted by `RateLimitMiddleware`.

    Keyed by `(bucket, is_service)` — the ceiling depends both on what the operation costs
    and on what the counter counts. `True` is a service token, whose `sub` is its own
    `client_id`, so one counter covers that whole integration; `False` is an exchanged
    token carrying a real user's `sub`, so the counter is per user.

    Every `(bucket, is_service)` pair `bucket_for` can return must have an entry: a missing
    one is a `KeyError` on the request that first hits it.
    """
    return InMemoryRateLimiter(cap_by_bucket={}, window_seconds=RATE_LIMIT_WINDOW_SECONDS)


def get_auth_config() -> AuthConfig:
    """Validation config for `HolahostAuthMiddleware`.

    Built with no arguments: `AuthConfig` reads its own five variables from the
    environment, and their names are a platform contract rather than this service's
    choice — so there is nothing here to map and nothing to keep in step.

    Read once, where a stack builds its edge, not per request: middleware is constructed
    at app-build time, so there is nothing to resolve it through and nothing to cache.
    """
    return AuthConfig()
