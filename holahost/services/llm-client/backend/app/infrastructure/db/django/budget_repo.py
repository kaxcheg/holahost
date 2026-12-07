"""`BudgetRepo` over Django ORM: a budget is an aggregate over the usage log for the current
window."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from holahost_django import DjangoUnitOfWork, translate_db_errors

from domain.entities.budget import Budget
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.client_id import ClientId
from domain.value_objects.provider_name import ProviderName
from domain.value_objects.token_count import TokenCount
from domain.value_objects.usage import Usage
from infrastructure.db.django.models import UsageRecordRow
from infrastructure.db.window import current_window_start


class DjangoBudgetRepo:
    """Sums the usage log over the current window, against the ceilings the composition root
    hands in.

    No lock, by the port's contract: one aggregate is one statement, and overspend within a single
    call is accepted.
    """

    def __init__(self, uow: DjangoUnitOfWork, caps: Mapping[BudgetScope, Usage]) -> None:
        self._uow = uow
        self._caps = caps

    def client_state(
        self,
        scope: Literal[BudgetScope.CLIENT, BudgetScope.CLIENT_DOWNGRADE],
        client_id: ClientId,
    ) -> Budget:
        downgraded = scope is BudgetScope.CLIENT_DOWNGRADE
        return self._budget(scope, client_id, Q(client_id=client_id.value, downgraded=downgraded))

    def provider_state(self, provider: ProviderName) -> Budget:
        return self._budget(BudgetScope.PROVIDER, provider, Q(provider=provider.value))

    def _budget(self, scope: BudgetScope, key: ClientId | ProviderName, subject: Q) -> Budget:
        # Asked for before the ORM is touched: outside `with uow:` the query would not fail
        # but run on a connection nobody returns to the pool.
        self._uow.connection()
        window_start = current_window_start()
        with translate_db_errors():
            spent = UsageRecordRow.objects.filter(subject, created_at__gte=window_start).aggregate(
                input_tokens=Coalesce(Sum("input_tokens"), 0),
                output_tokens=Coalesce(Sum("output_tokens"), 0),
            )
        return Budget(
            scope=scope,
            key=key,
            window_start=window_start,
            spent=Usage(
                input_tokens=TokenCount(int(spent["input_tokens"])),
                output_tokens=TokenCount(int(spent["output_tokens"])),
            ),
            caps=self._caps[scope],
        )
