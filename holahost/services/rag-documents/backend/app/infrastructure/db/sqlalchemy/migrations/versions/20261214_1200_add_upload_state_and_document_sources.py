"""add upload state and document sources

Revision ID: 20261214_1200
Revises: 20260809_1200
Create Date: 2026-12-14 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "20261214_1200"
down_revision = "20260809_1200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The state of a document's last upload. Each new column is nullable or has a default:
    # a rollout migrates before the new containers start, and until then the previous
    # release keeps inserting rows that do not name these columns. `indexed`, `1` and `0`
    # are what such a row means — it was indexed within its request, once.
    op.add_column(
        "documents", sa.Column("status", sa.Text, nullable=False, server_default="indexed")
    )
    op.add_column("documents", sa.Column("version", sa.Integer, nullable=False, server_default="1"))
    op.add_column(
        "documents", sa.Column("attempts", sa.Integer, nullable=False, server_default="0")
    )
    op.add_column("documents", sa.Column("failure_code", sa.Text, nullable=True))
    op.add_column("documents", sa.Column("failure_details", JSONB, nullable=True))

    # A document now exists before anything of it is indexed, so "at least one chunk" holds
    # for an indexed one only.
    op.drop_constraint("documents_chunk_count_positive", "documents", type_="check")
    op.create_check_constraint(
        "documents_chunk_count_non_negative", "documents", "chunk_count >= 0"
    )
    op.create_check_constraint(
        "documents_status_known", "documents", "status IN ('pending', 'indexed', 'failed')"
    )
    op.create_check_constraint(
        "documents_indexed_has_chunks", "documents", "status <> 'indexed' OR chunk_count >= 1"
    )
    # A failure with nothing to detail stores '{}' in `failure_details`, not NULL: NULL
    # means "not failed".
    op.create_check_constraint(
        "documents_failure_iff_failed",
        "documents",
        "(status = 'failed') = (failure_code IS NOT NULL)"
        " AND (failure_code IS NULL) = (failure_details IS NULL)",
    )
    op.create_check_constraint("documents_version_positive", "documents", "version >= 1")
    op.create_check_constraint("documents_attempts_non_negative", "documents", "attempts >= 0")

    # An uploaded file, one row per upload that is still of use: the upload whose content
    # is served, and the one waiting to be indexed — at most two per document.
    op.create_table(
        "document_sources",
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("mime_type", sa.Text, nullable=False),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.PrimaryKeyConstraint("document_id", "version", name="document_sources_pkey"),
        sa.CheckConstraint("version >= 1", name="document_sources_version_positive"),
    )

    # document_sources is subordinate to documents the way chunks is, and is isolated the
    # same way: no owner column of its own, the policy re-derives ownership through the
    # parent row. It holds a document whole, so it is the last table that could go without
    # one. FORCE alongside ENABLE, as for the other two tables.
    op.execute("ALTER TABLE document_sources ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_sources FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY owner_isolation ON document_sources
        USING (document_id IN (SELECT id FROM documents))
        WITH CHECK (document_id IN (SELECT id FROM documents))
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY owner_isolation ON document_sources")
    op.drop_table("document_sources")

    op.drop_constraint("documents_attempts_non_negative", "documents", type_="check")
    op.drop_constraint("documents_version_positive", "documents", type_="check")
    op.drop_constraint("documents_failure_iff_failed", "documents", type_="check")
    op.drop_constraint("documents_indexed_has_chunks", "documents", type_="check")
    op.drop_constraint("documents_status_known", "documents", type_="check")
    op.drop_constraint("documents_chunk_count_non_negative", "documents", type_="check")
    # Fails if a document with no chunks is stored — a pending or failed first upload,
    # which the schema below this revision has no way to hold. Delete those first.
    op.create_check_constraint("documents_chunk_count_positive", "documents", "chunk_count >= 1")

    op.drop_column("documents", "failure_details")
    op.drop_column("documents", "failure_code")
    op.drop_column("documents", "attempts")
    op.drop_column("documents", "version")
    op.drop_column("documents", "status")
