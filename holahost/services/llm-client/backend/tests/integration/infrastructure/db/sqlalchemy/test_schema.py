"""The schema as the FastAPI stack holds it: Alembic's revisions build what
`sqlalchemy/schema.py` declares, and the database keeps its invariants. Its peer is
`django/test_schema.py`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from holahost_db import IntegrityError
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, translate_db_errors
from sqlalchemy import insert
from tests._support.migrate import manage_process

from infrastructure.db.sqlalchemy.schema import usage_records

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
    def test_they_build_what_the_tables_declare(self, superuser_dsn: str) -> None:
        # `alembic check` fails on any operation autogenerate would still render — a column,
        # an index or a type the revisions and `sqlalchemy/schema.py` disagree about.
        result = manage_process("alembic", "check", superuser_dsn=superuser_dsn)

        assert result.returncode == 0, result.stdout + result.stderr


class TestTheDatabasesInvariants:
    @pytest.mark.parametrize(
        "changes", [{"input_tokens": -1}, {"output_tokens": -1}, {"latency_ms": -1}]
    )
    def test_a_negative_figure_is_refused(
        self, uow: SqlAlchemyUnitOfWork, changes: dict[str, object]
    ) -> None:
        with pytest.raises(IntegrityError), uow, translate_db_errors():
            uow.connection().execute(insert(usage_records).values(_row(**changes)))
