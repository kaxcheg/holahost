"""`UsageRepo` over Django ORM: the usage log, appended to and never changed."""

from __future__ import annotations

from holahost_django import DjangoUnitOfWork, translate_db_errors

from domain.entities.usage_record import UsageRecord
from infrastructure.db.django.models import UsageRecordRow


class DjangoUsageRepo:
    """Appends through the request's unit of work. No lock: nothing ever competes for a row."""

    def __init__(self, uow: DjangoUnitOfWork) -> None:
        self._uow = uow

    def add(self, record: UsageRecord) -> None:
        # Asked for before the ORM is touched: outside `with uow:` the insert would not fail
        # but run in a transaction of its own, on a connection nobody returns to the pool.
        self._uow.connection()
        row = UsageRecordRow(
            id=record.id,
            request_id=record.request_id,
            client_id=record.client_id.value,
            subject=record.subject.value,
            provider=record.provider.value,
            model=record.model.value,
            input_tokens=record.usage.input_tokens.value,
            output_tokens=record.usage.output_tokens.value,
            latency_ms=record.latency_ms,
            downgraded=record.downgraded,
            failed_over=record.failed_over,
            created_at=record.created_at,
        )
        with translate_db_errors():
            # `ignore_conflicts` is `ON CONFLICT DO NOTHING`: a transaction retried after a
            # conflict inserts the same record again, and that is redelivery rather than a
            # defect. The identifier is the table's only unique constraint, so it is the only
            # conflict there is to ignore.
            UsageRecordRow.objects.bulk_create([row], ignore_conflicts=True)
