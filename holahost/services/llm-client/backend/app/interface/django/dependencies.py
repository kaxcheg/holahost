"""The Django stack's composition of the per-request object graph, over Django ORM.

Its peer is `interface/fastapi/dependencies.py`, which composes the same graph over
SQLAlchemy. The process-wide singletons are the same objects — re-exported from
`interface/http/singletons.py`, which both stacks share — and what is defined here is what
only this stack has: the unit of work on Django's connection, the two ORM repositories
reading through it, and the use case built over them.

Plain functions, called by a view as `dependencies.<name>()`: DRF has no dependency graph
to resolve them through. Always through the module, never imported by name, so that a test
can put a fake in a dependency's place.
"""

from __future__ import annotations

import random
import time

from holahost_django import DjangoUnitOfWork

from application.use_cases.generate import GenerateUseCase
from infrastructure.db.django.budget_repo import DjangoBudgetRepo
from infrastructure.db.django.usage_repo import DjangoUsageRepo
from interface.http.singletons import (
    get_budget_caps,
    get_budget_policies,
    get_generation_provider,
    get_idempotency_store,
    get_providers_repo,
)

__all__ = [
    "get_budget_caps",
    "get_budget_policies",
    "get_generate_use_case",
    "get_generation_provider",
    "get_idempotency_store",
    "get_providers_repo",
    "get_uow",
]


def get_uow() -> DjangoUnitOfWork:
    return DjangoUnitOfWork()


def get_generate_use_case() -> GenerateUseCase:
    """The use case of one request, over that request's unit of work.

    The unit of work is one transaction on the request thread's connection, so it and both
    repositories reading through it are the request's own — built once here, and the same
    object handed to all three. The singletons behind it are the process's.
    """
    uow = get_uow()
    default_policy, overrides = get_budget_policies()
    return GenerateUseCase(
        providers=get_providers_repo(),
        generation_provider=get_generation_provider(),
        budget_repo=DjangoBudgetRepo(uow, get_budget_caps()),
        usage_repo=DjangoUsageRepo(uow),
        idempotency_store=get_idempotency_store(),
        uow=uow,
        default_budget_policy=default_policy,
        budget_policy_overrides=overrides,
        monotonic=time.monotonic,
        sleep=time.sleep,
        random=random.random,
    )
