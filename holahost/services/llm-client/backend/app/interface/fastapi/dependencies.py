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

import random
import time
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, build_engine
from sqlalchemy import Engine

from application.ports.budgets import BudgetRepo
from application.ports.generation import GenerationProvider
from application.ports.idempotency import IdempotencyStore
from application.ports.providers import ProvidersRepo
from application.ports.usage import UsageRepo
from application.use_cases.generate import GenerateUseCase
from infrastructure.db.sqlalchemy.budget_repo import SqlAlchemyBudgetRepo
from infrastructure.db.sqlalchemy.usage_repo import SqlAlchemyUsageRepo
from interface.http.singletons import (
    get_auth_config,
    get_budget_caps,
    get_budget_policies,
    get_generation_provider,
    get_idempotency_store,
    get_provider_keys,
    get_providers_repo,
    get_rate_limiter,
    get_registry,
    get_settings,
)

__all__ = [
    "get_auth_config",
    "get_budget_caps",
    "get_budget_policies",
    "get_budget_repo",
    "get_engine",
    "get_generate_use_case",
    "get_generation_provider",
    "get_idempotency_store",
    "get_provider_keys",
    "get_providers_repo",
    "get_rate_limiter",
    "get_registry",
    "get_settings",
    "get_uow",
    "get_usage_repo",
]


@lru_cache
def get_engine() -> Engine:
    # A service whose schema needs a per-connection codec (pgvector, say) wraps this in its
    # own `infrastructure/db/sqlalchemy/engine.py` and passes `on_connect=`.
    return build_engine(get_settings().database_url.get_secret_value())


def get_uow(engine: Annotated[Engine, Depends(get_engine)]) -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork(engine)


def get_budget_repo(uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)]) -> BudgetRepo:
    return SqlAlchemyBudgetRepo(uow, get_budget_caps())


def get_usage_repo(uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)]) -> UsageRepo:
    return SqlAlchemyUsageRepo(uow)


def get_generate_use_case(
    uow: Annotated[SqlAlchemyUnitOfWork, Depends(get_uow)],
    budget_repo: Annotated[BudgetRepo, Depends(get_budget_repo)],
    usage_repo: Annotated[UsageRepo, Depends(get_usage_repo)],
    providers: Annotated[ProvidersRepo, Depends(get_providers_repo)],
    generation_provider: Annotated[GenerationProvider, Depends(get_generation_provider)],
    idempotency_store: Annotated[IdempotencyStore, Depends(get_idempotency_store)],
) -> GenerateUseCase:
    """The use case of one request, over that request's unit of work.

    The unit of work is one connection slot, so it and both repositories reading through it are
    the request's own — FastAPI resolves `get_uow` once per request, which is what makes the
    three hold the same instance. The singletons behind it are the process's.
    """
    default_policy, overrides = get_budget_policies()
    return GenerateUseCase(
        providers=providers,
        generation_provider=generation_provider,
        budget_repo=budget_repo,
        usage_repo=usage_repo,
        idempotency_store=idempotency_store,
        uow=uow,
        default_budget_policy=default_policy,
        budget_policy_overrides=overrides,
        monotonic=time.monotonic,
        sleep=time.sleep,
        random=random.random,
    )
