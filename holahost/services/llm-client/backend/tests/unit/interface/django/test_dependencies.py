"""The Django stack's composition of one request's object graph, over Django ORM. Its peer
is `tests/unit/interface/fastapi/test_dependencies.py`.

The singletons behind the graph are no stack's and are tested where they are defined:
`tests/unit/interface/http/test_singletons.py`.

Nothing of `interface.django` is imported at the top of this module: its adapters import the
ORM's model, which exists only once Django is set up — `ensure_django` does that first.
"""

from __future__ import annotations

import pytest
from tests._support.django import ensure_django
from tests._support.settings import set_settings_env

from application.use_cases.generate import GenerateUseCase

pytestmark = pytest.mark.usefixtures("fresh_singletons")


def _use_cases_of(requests: int) -> list[GenerateUseCase]:
    """The use case a view is handed for each of `requests` requests, in order."""
    ensure_django()
    from interface.django import dependencies

    return [dependencies.get_generate_use_case() for _ in range(requests)]


class TestTheUseCaseOfARequest:
    def test_its_repositories_read_through_the_request_s_one_unit_of_work(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # One transaction per request: two units of work would have the budget read and the
        # usage write in different transactions.
        set_settings_env(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        [use_case] = _use_cases_of(1)

        from infrastructure.db.django.budget_repo import DjangoBudgetRepo
        from infrastructure.db.django.usage_repo import DjangoUsageRepo

        assert isinstance(use_case.budget_repo, DjangoBudgetRepo)
        assert isinstance(use_case.usage_repo, DjangoUsageRepo)
        assert use_case.budget_repo._uow is use_case.uow
        assert use_case.usage_repo._uow is use_case.uow

    def test_a_new_request_gets_a_new_unit_of_work(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_settings_env(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        first, second = _use_cases_of(2)

        assert first.uow is not second.uow
        assert first.idempotency_store is second.idempotency_store
