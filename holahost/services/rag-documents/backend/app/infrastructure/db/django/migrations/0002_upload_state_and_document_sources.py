"""add upload state and document sources

The Django counterpart of Alembic's `20261214_1200_add_upload_state_and_document_sources`,
in `sqlalchemy/migrations/versions/`: run after `0001_initial` on an empty database, it
leaves exactly the catalog that revision leaves. The model operations below are what
`makemigrations` writes for the models, in the order the Alembic revision adds the same
objects; the `RunSQL` ones were added by hand, for what the ORM has no declaration for.
"""

import django.db.models.deletion
import django.db.models.expressions
from django.db import migrations, models

# The foreign key Django was told not to create (`db_constraint=False` on
# `DocumentSourceRow.document`), written out: under the name Postgres gives it when the
# Alembic revision declares it inline, not deferrable, and cascading in the database —
# which is what deletes a document's files, for both stacks.
_DOCUMENT_SOURCES_DOCUMENT_FK = """
ALTER TABLE document_sources
    ADD CONSTRAINT document_sources_document_id_fkey
    FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE;
"""

# `document_sources` is subordinate to `documents` the way `chunks` is, and is isolated the
# same way: no owner column of its own, the policy re-derives ownership through the parent
# row. It holds a document whole, so it is the last table that could go without one. FORCE
# alongside ENABLE, as for the other two tables.
_DOCUMENT_SOURCES_RLS = """
ALTER TABLE document_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_sources FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON document_sources
    USING (document_id IN (SELECT id FROM documents))
    WITH CHECK (document_id IN (SELECT id FROM documents));
"""


def _check(sql: str) -> django.db.models.expressions.RawSQL:
    return django.db.models.expressions.RawSQL(sql, (), output_field=models.BooleanField())


class Migration(migrations.Migration):
    dependencies = [("rag_documents", "0001_initial")]

    operations = [
        # The state of a document's last upload. Each new column is nullable or has a
        # default in the database: a rollout migrates before the new containers start, and
        # until then the previous release keeps inserting rows that do not name these
        # columns. `indexed`, `1` and `0` are what such a row means.
        migrations.AddField(
            model_name="documentrow",
            name="status",
            field=models.TextField(db_default="indexed"),
        ),
        migrations.AddField(
            model_name="documentrow",
            name="version",
            field=models.IntegerField(db_default=1),
        ),
        migrations.AddField(
            model_name="documentrow",
            name="attempts",
            field=models.IntegerField(db_default=0),
        ),
        migrations.AddField(
            model_name="documentrow",
            name="failure_code",
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name="documentrow",
            name="failure_details",
            field=models.JSONField(null=True),
        ),
        # A document now exists before anything of it is indexed, so "at least one chunk"
        # holds for an indexed one only.
        migrations.RemoveConstraint(
            model_name="documentrow",
            name="documents_chunk_count_positive",
        ),
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=models.Q(("chunk_count__gte", 0)),
                name="documents_chunk_count_non_negative",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=_check("status IN ('pending', 'indexed', 'failed')"),
                name="documents_status_known",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=_check("status <> 'indexed' OR chunk_count >= 1"),
                name="documents_indexed_has_chunks",
            ),
        ),
        # A failure with nothing to detail stores '{}' in `failure_details`, not NULL: NULL
        # means "not failed".
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=_check(
                    "(status = 'failed') = (failure_code IS NOT NULL)"
                    " AND (failure_code IS NULL) = (failure_details IS NULL)"
                ),
                name="documents_failure_iff_failed",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=models.Q(("version__gte", 1)),
                name="documents_version_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentrow",
            constraint=models.CheckConstraint(
                condition=models.Q(("attempts__gte", 0)),
                name="documents_attempts_non_negative",
            ),
        ),
        # An uploaded file, one row per upload that is still of use: the upload whose
        # content is served, and the one waiting to be indexed — at most two per document.
        migrations.CreateModel(
            name="DocumentSourceRow",
            fields=[
                (
                    "pk",
                    models.CompositePrimaryKey(
                        "document_id",
                        "version",
                        blank=True,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "document",
                    models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="sources",
                        to="rag_documents.documentrow",
                    ),
                ),
                ("version", models.IntegerField()),
                ("mime_type", models.TextField()),
                ("content", models.BinaryField()),
            ],
            options={
                "db_table": "document_sources",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("version__gte", 1)),
                        name="document_sources_version_positive",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=_DOCUMENT_SOURCES_DOCUMENT_FK,
            reverse_sql=(
                "ALTER TABLE document_sources DROP CONSTRAINT document_sources_document_id_fkey;"
            ),
        ),
        migrations.RunSQL(
            sql=_DOCUMENT_SOURCES_RLS,
            reverse_sql="DROP POLICY owner_isolation ON document_sources;",
        ),
    ]
