"""The FastAPI stack's composition of one request's object graph, over SQLAlchemy. Its peer
is `tests/unit/interface/django/test_dependencies.py`.

The singletons behind the graph are no stack's and are tested where they are defined:
`tests/unit/interface/http/test_singletons.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from tests._support.settings import set_settings_env

from application.use_cases.generate import GenerateUseCase
from infrastructure.db.sqlalchemy.budget_repo import SqlAlchemyBudgetRepo
from infrastructure.db.sqlalchemy.usage_repo import SqlAlchemyUsageRepo
from interface.fastapi import dependencies

pytestmark = pytest.mark.usefixtures("fresh_singletons")


@pytest.fixture(autouse=True)
def _fresh_engine() -> Iterator[None]:
    """The one singleton that is this stack's own: an `Engine` built from a patched
    environment must not be the next test's."""
    dependencies.get_engine.cache_clear()
    yield
    dependencies.get_engine.cache_clear()


def _use_cases_of(requests: int) -> list[GenerateUseCase]:
    """The use case FastAPI resolves for each of `requests` requests, in order."""
    seen: list[GenerateUseCase] = []
    app = FastAPI()

    @app.get("/probe")
    def probe(
        use_case: Annotated[GenerateUseCase, Depends(dependencies.get_generate_use_case)],
    ) -> None:
        seen.append(use_case)

    client = TestClient(app)
    for _ in range(requests):
        client.get("/probe")
    return seen


class TestTheUseCaseOfARequest:
    def test_its_repositories_read_through_the_request_s_one_unit_of_work(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # One connection slot per request: two units of work would have the budget read and the
        # usage write on different transactions of different requests' connections.
        set_settings_env(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        [use_case] = _use_cases_of(1)

        assert isinstance(use_case.budget_repo, SqlAlchemyBudgetRepo)
        assert isinstance(use_case.usage_repo, SqlAlchemyUsageRepo)
        assert use_case.budget_repo._uow is use_case.uow
        assert use_case.usage_repo._uow is use_case.uow

    def test_a_new_request_gets_a_new_unit_of_work(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_settings_env(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        first, second = _use_cases_of(2)

        assert first.uow is not second.uow
        assert first.idempotency_store is second.idempotency_store
