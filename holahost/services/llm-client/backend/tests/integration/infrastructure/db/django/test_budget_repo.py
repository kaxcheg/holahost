"""`DjangoBudgetRepo` against Postgres: the pools, the window, and exhaustion — the cases
`sqlalchemy/test_budget_repo.py` holds the SQLAlchemy adapter to, and one only this
arrangement can show: the two stacks read each other's rows.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role.

The adapters are imported inside fixtures rather than at the top: they import the ORM's
model, which exists only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from tests._support.builders import make_record, make_usage

from domain.entities.usage_record import UsageRecord
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.client_id import ClientId
from domain.value_objects.provider_name import ProviderName
from infrastructure.db.sqlalchemy.budget_repo import SqlAlchemyBudgetRepo
from infrastructure.db.sqlalchemy.usage_repo import SqlAlchemyUsageRepo
from infrastructure.db.window import current_window_start

if TYPE_CHECKING:
    from infrastructure.db.django.budget_repo import DjangoBudgetRepo
    from infrastructure.db.django.usage_repo import DjangoUsageRepo

pytestmark = pytest.mark.integration

_CAPS = {
    BudgetScope.CLIENT: make_usage(1000, 100),
    BudgetScope.CLIENT_DOWNGRADE: make_usage(500, 50),
    BudgetScope.PROVIDER: make_usage(5000, 500),
}
_CLI_1 = ClientId("cli-1")


@pytest.fixture
def usage_repo(django_app: ASGIApp) -> DjangoUsageRepo:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.usage_repo import DjangoUsageRepo

    return DjangoUsageRepo()


@pytest.fixture
def budget_repo(django_app: ASGIApp) -> DjangoBudgetRepo:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.budget_repo import DjangoBudgetRepo

    return DjangoBudgetRepo(_CAPS)


def _add(uow: DjangoUnitOfWork, repo: DjangoUsageRepo, *records: UsageRecord) -> None:
    with uow:
        for record in records:
            repo.add(record)


class TestAnEmptyLog:
    def test_nothing_is_spent_in_a_window_starting_at_midnight_utc(
        self, django_uow: DjangoUnitOfWork, budget_repo: DjangoBudgetRepo
    ) -> None:
        with django_uow:
            budget = budget_repo.client_state(BudgetScope.CLIENT, _CLI_1)

        assert budget.spent == make_usage(0, 0)
        assert budget.caps == _CAPS[BudgetScope.CLIENT]
        assert budget.window_start == current_window_start()
        assert not budget.is_exhausted


class TestThePools:
    @pytest.fixture(autouse=True)
    def _log(self, django_uow: DjangoUnitOfWork, usage_repo: DjangoUsageRepo) -> None:
        _add(
            django_uow,
            usage_repo,
            make_record(client_id="cli-1", usage=make_usage(100, 10)),
            make_record(client_id="cli-1", usage=make_usage(20, 2)),
            make_record(client_id="cli-1", usage=make_usage(7, 1), downgraded=True),
            make_record(client_id="cli-2", usage=make_usage(900, 90)),
            make_record(client_id="cli-2", provider="other-vendor", usage=make_usage(3, 3)),
        )

    def test_the_client_pool_is_its_own_calls_that_were_not_downgraded(
        self, django_uow: DjangoUnitOfWork, budget_repo: DjangoBudgetRepo
    ) -> None:
        with django_uow:
            budget = budget_repo.client_state(BudgetScope.CLIENT, _CLI_1)

        assert budget.spent == make_usage(120, 12)

    def test_the_downgrade_pool_is_its_own_downgraded_calls(
        self, django_uow: DjangoUnitOfWork, budget_repo: DjangoBudgetRepo
    ) -> None:
        with django_uow:
            budget = budget_repo.client_state(BudgetScope.CLIENT_DOWNGRADE, _CLI_1)

        assert budget.spent == make_usage(7, 1)

    def test_a_provider_is_every_callers_calls_at_it(
        self, django_uow: DjangoUnitOfWork, budget_repo: DjangoBudgetRepo
    ) -> None:
        with django_uow:
            budget = budget_repo.provider_state(ProviderName("anthropic"))

        assert budget.spent == make_usage(1027, 103)
        assert budget.caps == _CAPS[BudgetScope.PROVIDER]

    def test_the_other_stack_s_repository_counts_the_same_spend(
        self, uow: SqlAlchemyUnitOfWork
    ) -> None:
        """The log the Django adapter wrote, summed by the SQLAlchemy one: an environment
        moved from one stack to the other goes on charging against the same budget."""
        with uow:
            other_stack = SqlAlchemyBudgetRepo(uow, _CAPS)
            client = other_stack.client_state(BudgetScope.CLIENT, _CLI_1)
            downgrade = other_stack.client_state(BudgetScope.CLIENT_DOWNGRADE, _CLI_1)
            provider = other_stack.provider_state(ProviderName("anthropic"))

        assert client.spent == make_usage(120, 12)
        assert downgrade.spent == make_usage(7, 1)
        assert provider.spent == make_usage(1027, 103)


class TestTheWindow:
    def test_a_call_before_midnight_utc_is_not_counted(
        self,
        django_uow: DjangoUnitOfWork,
        usage_repo: DjangoUsageRepo,
        budget_repo: DjangoBudgetRepo,
    ) -> None:
        _add(
            django_uow,
            usage_repo,
            make_record(
                usage=make_usage(100, 10),
                created_at=current_window_start() - timedelta(microseconds=1),
            ),
            make_record(usage=make_usage(5, 1)),
        )

        with django_uow:
            budget = budget_repo.provider_state(ProviderName("anthropic"))

        assert budget.spent == make_usage(5, 1)


class TestExhaustion:
    def test_reaching_a_ceiling_exhausts_the_budget(
        self,
        django_uow: DjangoUnitOfWork,
        usage_repo: DjangoUsageRepo,
        budget_repo: DjangoBudgetRepo,
    ) -> None:
        _add(django_uow, usage_repo, make_record(client_id="cli-1", usage=make_usage(1000, 0)))

        with django_uow:
            budget = budget_repo.client_state(BudgetScope.CLIENT, _CLI_1)

        assert budget.is_exhausted


class TestWhatTheOtherStackWroteIsRead:
    def test_a_record_the_sqlalchemy_repository_appended_is_counted(
        self, uow: SqlAlchemyUnitOfWork, django_uow: DjangoUnitOfWork, budget_repo: DjangoBudgetRepo
    ) -> None:
        with uow:
            SqlAlchemyUsageRepo(uow).add(make_record(client_id="cli-1", usage=make_usage(40, 4)))

        with django_uow:
            budget = budget_repo.client_state(BudgetScope.CLIENT, _CLI_1)

        assert budget.spent == make_usage(40, 4)
