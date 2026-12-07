"""The service's table as a Django model. Its peer is `sqlalchemy/schema.py`, the same
table as SQLAlchemy describes it.

A row, not an entity: the domain's `UsageRecord` stays persistence-ignorant, and the
attribute<->column bridge and value-object conversion live in each adapter — the same
division the SQLAlchemy side makes between its `schema.py` and its repositories.

Every name the database sees is spelt out — the table, its constraints, its indexes — and
each is the name `sqlalchemy/schema.py`'s naming convention gives the same object. Django would
otherwise invent its own, and the two stacks would describe two different schemas. One
name it cannot be given here: Django always calls a primary key `<table>_pkey`, so the
migration renames it to the convention's `pk_usage_records`.

Every field carries its type annotation, which Django itself does not need. The type
checker does: `django-stubs` resolves a field's Python type through a mypy plugin that
imports the project's settings module, and this service has none — Django is configured in
code, from the validated `Settings` (`holahost_django.conf`). Written out, the types are
checked with no plugin and no second, tooling-only description of the project.
"""

from __future__ import annotations

import datetime
import uuid

from django.db import models
from django.db.models import Q


class UsageRecordRow(models.Model):
    """The usage log: one row per provider call whose usage the provider confirmed — an
    answer or a content refusal. Append-only, and the source of every budget: spend in a
    window is an aggregate over it."""

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(primary_key=True)
    # X-Request-ID: correlation with the logs, not the identity — two paid generations may
    # share it.
    request_id: models.TextField[str, str] = models.TextField()
    client_id: models.TextField[str, str] = models.TextField()
    subject: models.TextField[str, str] = models.TextField()
    # Strings, not references: a model removed from the registry stays readable in its
    # history.
    provider: models.TextField[str, str] = models.TextField()
    model: models.TextField[str, str] = models.TextField()
    input_tokens: models.IntegerField[int, int] = models.IntegerField()
    output_tokens: models.IntegerField[int, int] = models.IntegerField()
    latency_ms: models.IntegerField[int, int] = models.IntegerField()
    downgraded: models.BooleanField[bool, bool] = models.BooleanField()
    failed_over: models.BooleanField[bool, bool] = models.BooleanField()
    created_at: models.DateTimeField[datetime.datetime, datetime.datetime] = models.DateTimeField()

    class Meta:
        db_table = "usage_records"
        # Every constraint spelled out: a CHECK in the schema is an invariant the database
        # enforces whatever code path wrote the row, where the same rule in an entity
        # holds only for rows that went through it.
        constraints = (
            models.CheckConstraint(
                condition=Q(input_tokens__gte=0) & Q(output_tokens__gte=0),
                name="ck_usage_records_tokens_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(latency_ms__gte=0), name="ck_usage_records_latency_non_negative"
            ),
        )
        # The two dimensions spend is asked about — per caller and per provider — which are
        # also the two the budget check aggregates over.
        indexes = (
            models.Index(
                fields=["client_id", "created_at"], name="ix_usage_records_client_id_created_at"
            ),
            models.Index(
                fields=["provider", "created_at"], name="ix_usage_records_provider_created_at"
            ),
        )
