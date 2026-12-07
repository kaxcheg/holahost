"""create documents and chunks

The Django counterpart of Alembic's `20260809_1200_create_documents_and_chunks`, in
`sqlalchemy/migrations/versions/`: run against an empty database, each leaves exactly the
same catalog behind. The model operations below are what
`makemigrations` wrote; the `RunSQL` ones were added by hand, for what the ORM has no
declaration for.
"""

import django.db.models.deletion
import django.db.models.expressions
import pgvector.django
from django.db import migrations, models

# Postgres RLS is the sole enforcement of "an owner never sees/writes another owner's row" —
# the repositories do not filter by owner in their own queries. FORCE is required alongside
# ENABLE: by default RLS does not apply to a table's owning role, only to other roles. A
# true superuser connection bypasses RLS unconditionally regardless of FORCE — that boundary
# is enforced by which role the application connects as, not by anything in this migration.
_DOCUMENTS_RLS = """
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON documents
    USING (owner_subject = current_setting('app.current_owner', true))
    WITH CHECK (owner_subject = current_setting('app.current_owner', true));
"""

# `chunks` has no owner column of its own — it is subordinate to `documents` and has no
# repository of its own — so its policy re-derives ownership through the parent row, which
# is itself already RLS-filtered in the same transaction.
_CHUNKS_RLS = """
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON chunks
    USING (document_id IN (SELECT id FROM documents))
    WITH CHECK (document_id IN (SELECT id FROM documents));
"""

# The foreign key Django was told not to create (`db_constraint=False` on
# `ChunkRow.document`), written out: under the name Postgres gives it when the Alembic
# revision declares it inline, not deferrable, and cascading in the database — which is
# what deletes a document's chunks, for both stacks.
_CHUNKS_DOCUMENT_FK = """
ALTER TABLE chunks
    ADD CONSTRAINT chunks_document_id_fkey
    FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        pgvector.django.VectorExtension(),
        migrations.CreateModel(
            name="DocumentRow",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("owner_subject", models.TextField()),
                ("name", models.TextField()),
                ("mime_type", models.TextField()),
                ("chunk_count", models.IntegerField()),
                ("created_at", models.DateTimeField()),
                ("updated_at", models.DateTimeField()),
            ],
            options={
                "db_table": "documents",
                "indexes": [
                    models.Index(fields=["owner_subject"], name="idx_documents_owner_subject")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=django.db.models.expressions.RawSQL(
                            "btrim(name) <> ''", (), output_field=models.BooleanField()
                        ),
                        name="documents_name_not_blank",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("chunk_count__gte", 1)),
                        name="documents_chunk_count_positive",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("updated_at__gte", models.F("created_at"))),
                        name="documents_updated_not_before",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ChunkRow",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                # Second, where `makemigrations` puts a relation last: the columns are
                # created in this order, and it is the order the Alembic revision uses.
                (
                    "document",
                    models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="chunks",
                        to="rag_documents.documentrow",
                    ),
                ),
                ("idx", models.IntegerField()),
                ("text", models.TextField()),
                ("page", models.IntegerField(null=True)),
                ("embedding", pgvector.django.VectorField(dimensions=384)),
            ],
            options={
                "db_table": "chunks",
                "indexes": [models.Index(fields=["document"], name="idx_chunks_document_id")],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("idx__gte", 0)), name="chunks_idx_non_negative"
                    ),
                    models.CheckConstraint(
                        condition=django.db.models.expressions.RawSQL(
                            "btrim(text) <> ''", (), output_field=models.BooleanField()
                        ),
                        name="chunks_text_not_blank",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("page__isnull", True), ("page__gte", 1), _connector="OR"
                        ),
                        name="chunks_page_positive",
                    ),
                    models.UniqueConstraint(
                        fields=("document", "idx"), name="chunks_document_idx_uniq"
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=_CHUNKS_DOCUMENT_FK,
            reverse_sql="ALTER TABLE chunks DROP CONSTRAINT chunks_document_id_fkey;",
        ),
        migrations.RunSQL(
            sql=_DOCUMENTS_RLS,
            reverse_sql="DROP POLICY owner_isolation ON documents;",
        ),
        migrations.RunSQL(
            sql=_CHUNKS_RLS,
            reverse_sql="DROP POLICY owner_isolation ON chunks;",
        ),
    ]
