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
from typing import Any

from django.db import models
from django.db.models import F, Q
from django.db.models.expressions import RawSQL
from pgvector.django import VectorField

from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.embedding import EMBEDDING_DIM

# The statuses as the CHECK below lists them: the domain's, in its order. The migration
# that created the constraint spells them out — a migration records the schema of its own
# release — so a status added to `DocumentStatus` makes `makemigrations` write a new one,
# and `test_migration_stacks.py` holds the database to the domain.
_STATUSES = ", ".join(f"'{status}'" for status in DocumentStatus)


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
    # The state of the document's last upload. Added by a later migration, hence last, and
    # with defaults in the database (`db_default`, not `default`): a rollout migrates before
    # the new containers start, and until then the previous release keeps inserting rows
    # that do not name these columns — `indexed`, `1` and `0` are what such a row means.
    status: models.TextField[str, str] = models.TextField(db_default=DocumentStatus.INDEXED.value)
    version: models.IntegerField[int, int] = models.IntegerField(db_default=1)
    attempts: models.IntegerField[int, int] = models.IntegerField(db_default=0)
    failure_code: models.TextField[str | None, str | None] = models.TextField(null=True)
    failure_details: models.JSONField[dict[str, Any] | None, dict[str, Any] | None] = (
        models.JSONField(null=True)
    )

    class Meta:
        db_table = "documents"
        constraints = (
            models.CheckConstraint(
                condition=_check("btrim(name) <> ''"), name="documents_name_not_blank"
            ),
            models.CheckConstraint(
                condition=Q(chunk_count__gte=0), name="documents_chunk_count_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(updated_at__gte=F("created_at")), name="documents_updated_not_before"
            ),
            models.CheckConstraint(
                condition=_check(f"status IN ({_STATUSES})"),
                name="documents_status_known",
            ),
            models.CheckConstraint(
                condition=_check(f"status <> '{DocumentStatus.INDEXED}' OR chunk_count >= 1"),
                name="documents_indexed_has_chunks",
            ),
            # A failure with nothing to detail stores '{}' in `failure_details`, not NULL:
            # NULL means "not failed".
            models.CheckConstraint(
                condition=_check(
                    f"(status = '{DocumentStatus.FAILED}') = (failure_code IS NOT NULL)"
                    " AND (failure_code IS NULL) = (failure_details IS NULL)"
                ),
                name="documents_failure_iff_failed",
            ),
            models.CheckConstraint(condition=Q(version__gte=1), name="documents_version_positive"),
            models.CheckConstraint(
                condition=Q(attempts__gte=0), name="documents_attempts_non_negative"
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


class DocumentSourceRow(models.Model):
    """An uploaded file, one row per upload that is still of use: the upload whose content
    is served, and the one waiting to be indexed — at most two per document."""

    # The table's key is the pair, as it is for the FastAPI stack: no surrogate column.
    pk = models.CompositePrimaryKey("document_id", "version")
    # As `ChunkRow.document`: no constraint and no index from Django, `DO_NOTHING` on
    # delete — the migration adds the foreign key in SQL, cascading in the database.
    document: models.ForeignKey[DocumentRow, DocumentRow] = models.ForeignKey(
        DocumentRow,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,
        related_name="sources",
    )
    version: models.IntegerField[int, int] = models.IntegerField()
    mime_type: models.TextField[str, str] = models.TextField()
    content: models.BinaryField[bytes, bytes | memoryview] = models.BinaryField()

    class Meta:
        db_table = "document_sources"
        constraints = (
            models.CheckConstraint(
                condition=Q(version__gte=1), name="document_sources_version_positive"
            ),
        )
