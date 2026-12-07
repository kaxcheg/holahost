"""The schema as the Django stack holds it: Django's migrations build what
`django/models.py` declares, and the database keeps its invariants. Its peer is
`sqlalchemy/test_schema.py`.

The model is imported inside the test rather than at the top: it exists only once Django is
set up — and `django_uow` depends on what sets it up.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from holahost_db import IntegrityError
from holahost_django import DjangoUnitOfWork, translate_db_errors
from tests._support.migrate import manage_process

pytestmark = pytest.mark.integration


def _row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": uuid.uuid4(),
        "request_id": "req-1",
        "client_id": "cli-1",
        "subject": "cli-1",
        "provider": "anthropic",
        "model": "claude-haiku-4-5",
        "input_tokens": 10,
        "output_tokens": 5,
        "latency_ms": 900,
        "downgraded": False,
        "failed_over": False,
        "created_at": datetime.now(tz=UTC),
    }
    return {**row, **changes}


class TestTheMigrations:
    def test_they_build_what_the_models_declare(self, superuser_dsn: str) -> None:
        # `makemigrations --check` fails while a migration is still to be written — a field,
        # an index or an option the migrations and `django/models.py` disagree about.
        result = manage_process(
            "django", "makemigrations", "--check", "--dry-run", superuser_dsn=superuser_dsn
        )

        assert result.returncode == 0, result.stdout + result.stderr


class TestTheDatabasesInvariants:
    @pytest.mark.parametrize(
        "changes", [{"input_tokens": -1}, {"output_tokens": -1}, {"latency_ms": -1}]
    )
    def test_a_negative_figure_is_refused(
        self, django_uow: DjangoUnitOfWork, changes: dict[str, object]
    ) -> None:
        """The CHECK is the database's, whichever stack wrote the row — and its violation
        reaches the caller as the storage contract's `IntegrityError`, through Django's own
        error wrapping."""
        from infrastructure.db.django.models import UsageRecordRow

        with pytest.raises(IntegrityError), django_uow, translate_db_errors():
            UsageRecordRow.objects.create(**_row(**changes))
