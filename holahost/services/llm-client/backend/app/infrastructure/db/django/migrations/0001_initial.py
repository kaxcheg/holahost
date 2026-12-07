"""create usage_records

The Django counterpart of Alembic's `f164b34680c6`, in `sqlalchemy/migrations/versions/`: run
against an empty database, each leaves exactly the same catalog behind. The model operation
below is what `makemigrations` wrote; the `RunSQL` one was added by hand, for what the ORM
has no declaration for.
"""

from django.db import migrations, models

_NAME_THE_PRIMARY_KEY = """
ALTER TABLE usage_records
    RENAME CONSTRAINT usage_records_pkey TO pk_usage_records;
"""

_UNNAME_THE_PRIMARY_KEY = """
ALTER TABLE usage_records
    RENAME CONSTRAINT pk_usage_records TO usage_records_pkey;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="UsageRecordRow",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("request_id", models.TextField()),
                ("client_id", models.TextField()),
                ("subject", models.TextField()),
                ("provider", models.TextField()),
                ("model", models.TextField()),
                ("input_tokens", models.IntegerField()),
                ("output_tokens", models.IntegerField()),
                ("latency_ms", models.IntegerField()),
                ("downgraded", models.BooleanField()),
                ("failed_over", models.BooleanField()),
                ("created_at", models.DateTimeField()),
            ],
            options={
                "db_table": "usage_records",
                "indexes": [
                    models.Index(
                        fields=["client_id", "created_at"],
                        name="ix_usage_records_client_id_created_at",
                    ),
                    models.Index(
                        fields=["provider", "created_at"],
                        name="ix_usage_records_provider_created_at",
                    ),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("input_tokens__gte", 0), ("output_tokens__gte", 0)),
                        name="ck_usage_records_tokens_non_negative",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("latency_ms__gte", 0)),
                        name="ck_usage_records_latency_non_negative",
                    ),
                ],
            },
        ),
        # Django names a primary key `<table>_pkey` and offers no way to say otherwise.
        # The schema's naming convention — and so the Alembic revision — calls it
        # `pk_usage_records`; renamed here, the constraint and the index behind it.
        migrations.RunSQL(sql=_NAME_THE_PRIMARY_KEY, reverse_sql=_UNNAME_THE_PRIMARY_KEY),
    ]
