"""The service's tables as SQLAlchemy describes them. Their peer is
``django/models.py``, the same tables as Django models.

These ``Table`` objects drive both the Core queries in the SQLAlchemy adapters and the
Alembic migrations (``migrations/env.py`` exposes ``metadata`` as ``target_metadata``).
Domain entities stay persistence-ignorant — the column<->attribute bridge and
value-object conversion live in each adapter's in-module data mapper, not here.
"""

from __future__ import annotations

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID

from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.embedding import EMBEDDING_DIM

# The statuses as the CHECK below lists them: the domain's, in its order. The revision that
# created the constraint spells them out — a migration records the schema of its own
# release — so a status added to `DocumentStatus` needs a revision of its own, and
# `test_migration_stacks.py` holds the database to the domain.
_STATUSES = ", ".join(f"'{status}'" for status in DocumentStatus)

# No naming convention on this `MetaData`, and that is a decision rather than an omission.
# Every constraint below is named explicitly and the migration created it under that name,
# so adding the platform convention here would rename all of them in the model only —
# `ck_documents_documents_name_not_blank` against the `documents_name_not_blank` that is in
# the database — and every `--autogenerate` after that would propose a rename nobody asked
# for. A schema that starts with the convention (see `holahost/templates/service/`) gets it
# for free; retrofitting one costs a rename migration and buys nothing here.
metadata = MetaData()

documents = Table(
    "documents",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("owner_subject", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("mime_type", Text, nullable=False),
    Column("chunk_count", Integer, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    Column("updated_at", TIMESTAMP(timezone=True), nullable=False),
    # The state of the document's last upload. Added by a later revision, hence last, and
    # with defaults: a rollout migrates before the new containers start, and until then the
    # previous release keeps inserting rows that do not name these columns — `indexed`,
    # `1` and `0` are what such a row means.
    Column("status", Text, nullable=False, server_default=DocumentStatus.INDEXED.value),
    Column("version", Integer, nullable=False, server_default="1"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("failure_code", Text, nullable=True),
    # `none_as_null`: Python's `None` is stored as SQL NULL, where SQLAlchemy's default for
    # a JSON column is the JSON value `null` — which is not NULL, and would fail the
    # constraint below for every document that has not failed.
    Column("failure_details", JSONB(none_as_null=True), nullable=True),
    CheckConstraint("btrim(name) <> ''", name="documents_name_not_blank"),
    CheckConstraint("chunk_count >= 0", name="documents_chunk_count_non_negative"),
    CheckConstraint("updated_at >= created_at", name="documents_updated_not_before"),
    CheckConstraint(f"status IN ({_STATUSES})", name="documents_status_known"),
    CheckConstraint(
        f"status <> '{DocumentStatus.INDEXED}' OR chunk_count >= 1",
        name="documents_indexed_has_chunks",
    ),
    # A failure with nothing to detail stores '{}' in `failure_details`, not NULL: NULL
    # means "not failed".
    CheckConstraint(
        f"(status = '{DocumentStatus.FAILED}') = (failure_code IS NOT NULL)"
        " AND (failure_code IS NULL) = (failure_details IS NULL)",
        name="documents_failure_iff_failed",
    ),
    CheckConstraint("version >= 1", name="documents_version_positive"),
    CheckConstraint("attempts >= 0", name="documents_attempts_non_negative"),
)

chunks = Table(
    "chunks",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column(
        "document_id",
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("idx", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("page", Integer, nullable=True),
    Column("embedding", Vector(EMBEDDING_DIM), nullable=False),
    CheckConstraint("idx >= 0", name="chunks_idx_non_negative"),
    CheckConstraint("btrim(text) <> ''", name="chunks_text_not_blank"),
    CheckConstraint("page IS NULL OR page >= 1", name="chunks_page_positive"),
    UniqueConstraint("document_id", "idx", name="chunks_document_idx_uniq"),
)

# An uploaded file, one row per upload that is still of use: the upload whose content is
# served, and the one waiting to be indexed — at most two per document.
document_sources = Table(
    "document_sources",
    metadata,
    Column(
        "document_id",
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("version", Integer, nullable=False),
    Column("mime_type", Text, nullable=False),
    Column("content", LargeBinary, nullable=False),
    PrimaryKeyConstraint("document_id", "version", name="document_sources_pkey"),
    CheckConstraint("version >= 1", name="document_sources_version_positive"),
)

Index("idx_documents_owner_subject", documents.c.owner_subject)
Index("idx_chunks_document_id", chunks.c.document_id)
