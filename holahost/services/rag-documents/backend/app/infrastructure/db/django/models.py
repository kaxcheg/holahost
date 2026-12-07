"""The service's tables as Django models. Their peer is `sqlalchemy/schema.py`, the same
tables as SQLAlchemy describes them.

Rows, not entities: the domain's `Document` and `Chunk` stay persistence-ignorant, and the
attribute<->column bridge and value-object conversion live in each adapter's in-module
data mapper — the same division the SQLAlchemy side makes between its `schema.py` and its
repositories.

Every name the database sees is spelt out — tables, constraints, indexes — and each is the
name `sqlalchemy/schema.py` gives the same object. Django would otherwise invent its own,
and the two stacks would describe two different schemas.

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
from django.db.models import F, Q
from django.db.models.expressions import RawSQL
from pgvector.django import VectorField

from domain.value_objects.embedding import EMBEDDING_DIM


def _check(sql: str) -> RawSQL:
    """A CHECK condition written as the SQL the Alembic revision uses for the same one.

    For a condition the ORM's lookups cannot say in the same words: `~Q(name__trim="")`
    reaches Postgres as `NOT (btrim(name) = '')`, which holds for the same rows and reads
    differently in the catalog — and identical catalogs are what the two stacks are
    checked against.
    """
    # The injection check is silenced on purpose: the SQL is a literal of this module,
    # written into DDL once, by a migration — never built from anything a caller sent.
    return RawSQL(sql, (), output_field=models.BooleanField())  # noqa: S611


class DocumentRow(models.Model):
    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(primary_key=True)
    owner_subject: models.TextField[str, str] = models.TextField()
    name: models.TextField[str, str] = models.TextField()
    mime_type: models.TextField[str, str] = models.TextField()
    chunk_count: models.IntegerField[int, int] = models.IntegerField()
    created_at: models.DateTimeField[datetime.datetime, datetime.datetime] = models.DateTimeField()
    updated_at: models.DateTimeField[datetime.datetime, datetime.datetime] = models.DateTimeField()

    class Meta:
        db_table = "documents"
        constraints = (
            models.CheckConstraint(
                condition=_check("btrim(name) <> ''"), name="documents_name_not_blank"
            ),
            models.CheckConstraint(
                condition=Q(chunk_count__gte=1), name="documents_chunk_count_positive"
            ),
            models.CheckConstraint(
                condition=Q(updated_at__gte=F("created_at")), name="documents_updated_not_before"
            ),
        )
        indexes = (models.Index(fields=["owner_subject"], name="idx_documents_owner_subject"),)


class ChunkRow(models.Model):
    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(primary_key=True)
    # No constraint and no index from Django, and `DO_NOTHING` on delete. The foreign key
    # exists — the migration adds it in SQL, under the name Postgres gives it for the
    # FastAPI stack and with `ON DELETE CASCADE`. Django can declare neither: it names a
    # foreign key itself, makes it deferrable, and emulates a cascade in Python instead of
    # asking the database for one. `DO_NOTHING` is what leaves the cascade to Postgres.
    document: models.ForeignKey[DocumentRow, DocumentRow] = models.ForeignKey(
        DocumentRow,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,
        related_name="chunks",
    )
    idx: models.IntegerField[int, int] = models.IntegerField()
    text: models.TextField[str, str] = models.TextField()
    page: models.IntegerField[int | None, int | None] = models.IntegerField(null=True)
    embedding = VectorField(dimensions=EMBEDDING_DIM)

    class Meta:
        db_table = "chunks"
        constraints = (
            models.CheckConstraint(condition=Q(idx__gte=0), name="chunks_idx_non_negative"),
            models.CheckConstraint(
                condition=_check("btrim(text) <> ''"), name="chunks_text_not_blank"
            ),
            models.CheckConstraint(
                condition=Q(page__isnull=True) | Q(page__gte=1), name="chunks_page_positive"
            ),
            models.UniqueConstraint(fields=["document", "idx"], name="chunks_document_idx_uniq"),
        )
        indexes = (models.Index(fields=["document"], name="idx_chunks_document_id"),)
