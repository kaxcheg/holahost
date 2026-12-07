"""The process-wide objects both web stacks are composed from.

`@lru_cache` getters are true process-wide singletons and must not be rebuilt per request:
the registry and what is built from it, the provider's chat models, the idempotency store,
the rate limiter's counters, the validated settings. None of them knows which stack serves
the request — nothing here imports FastAPI, Django or a database driver — so each stack's
own composition (`interface/fastapi/dependencies.py` over SQLAlchemy,
`interface/django/dependencies.py` over Django ORM) adds only what is its own: the unit of
work, the two repositories reading through it, and the use case built over them.

One set of getters rather than one per stack, so that "the idempotency store" is the same
object whichever stack asks, and a startup check made through one of these has checked
what the serving stack will use.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import timedelta
from functools import lru_cache

from holahost_auth import AuthConfig
from holahost_http import InMemoryRateLimiter, RateLimiter
from pydantic import SecretStr

from application.ports.generation import GenerationProvider
from application.ports.idempotency import IdempotencyStore
from application.ports.providers import ProvidersRepo
from config.provider_keys import read_provider_keys
from config.registry import RegistryFile, read_registry
from config.settings import Settings
from domain.value_objects.budget_policy import BudgetPolicy
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.client_id import ClientId
from domain.value_objects.token_count import TokenCount
from domain.value_objects.usage import Usage
from infrastructure.idempotency.in_memory_idempotency_store import InMemoryIdempotencyStore
from infrastructure.providers.dialects import DIALECTS
from infrastructure.providers.langchain_generation_provider import build_generation_provider
from infrastructure.registry.config_providers_repo import load_providers_repo
from interface.http.edge import GENERATE_BUCKET, RATE_LIMIT_WINDOW_SECONDS


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache
def get_registry() -> RegistryFile:
    return read_registry()


@lru_cache
def get_providers_repo() -> ProvidersRepo:
    return load_providers_repo(get_registry(), supported=DIALECTS)


@lru_cache
def get_provider_keys() -> Mapping[str, SecretStr]:
    return read_provider_keys(get_registry(), os.environ)


@lru_cache
def get_generation_provider() -> GenerationProvider:
    # The repository first: it refuses an enabled provider with no adapter, which building the chat
    # models would otherwise meet as a bare `KeyError`.
    get_providers_repo()
    return build_generation_provider(get_registry(), get_provider_keys())


@lru_cache
def get_budget_caps() -> Mapping[BudgetScope, Usage]:
    """The budget's ceilings per scope, as the budget repository takes them."""
    settings = get_settings()
    return {
        BudgetScope.CLIENT: _usage(
            settings.budget_cap_client_input_tokens, settings.budget_cap_client_output_tokens
        ),
        BudgetScope.CLIENT_DOWNGRADE: _usage(
            settings.budget_cap_client_downgrade_input_tokens,
            settings.budget_cap_client_downgrade_output_tokens,
        ),
        BudgetScope.PROVIDER: _usage(
            settings.budget_cap_provider_input_tokens, settings.budget_cap_provider_output_tokens
        ),
    }


def _usage(input_tokens: int, output_tokens: int) -> Usage:
    return Usage(input_tokens=TokenCount(input_tokens), output_tokens=TokenCount(output_tokens))


@lru_cache
def get_budget_policies() -> tuple[BudgetPolicy, Mapping[ClientId, BudgetPolicy]]:
    """The exhaustion policy: the default, and the callers that override it."""
    policies = get_registry().on_budget_exhausted
    overrides = {
        ClientId(client): BudgetPolicy(policy) for client, policy in policies.overrides.items()
    }
    return BudgetPolicy(policies.default), overrides


@lru_cache
def get_idempotency_store() -> IdempotencyStore:
    return InMemoryIdempotencyStore(timedelta(seconds=get_settings().idempotency_key_ttl_seconds))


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
    settings = get_settings()
    return InMemoryRateLimiter(
        cap_by_bucket={
            (GENERATE_BUCKET, False): settings.rate_limit_user_generate,
            (GENERATE_BUCKET, True): settings.rate_limit_service_generate,
        },
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )


def get_auth_config() -> AuthConfig:
    """Validation config for `HolahostAuthMiddleware`.

    Built with no arguments: `AuthConfig` reads its own five variables from the
    environment, and their names are a platform contract rather than this service's
    choice — so there is nothing here to map and nothing to keep in step.

    Read once, where a stack builds its edge, not per request: middleware is constructed
    at app-build time, so there is nothing to resolve it through and nothing to cache.
    """
    return AuthConfig()
