"""`DjangoUsageRepo` against Postgres: appending, and absorbing a re-insert — the cases
`sqlalchemy/test_usage_repo.py` holds the SQLAlchemy adapter to.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role.

The adapter is imported inside the fixture rather than at the top: it imports the ORM's
model, which exists only once Django is set up — and `django_uow` depends on what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import RowMapping, select
from tests._support.builders import make_record, make_usage

from infrastructure.db.sqlalchemy.schema import usage_records

if TYPE_CHECKING:
    from infrastructure.db.django.usage_repo import DjangoUsageRepo

pytestmark = pytest.mark.integration


@pytest.fixture
def repo(django_uow: DjangoUnitOfWork) -> DjangoUsageRepo:
    from infrastructure.db.django.usage_repo import DjangoUsageRepo

    return DjangoUsageRepo(django_uow)


def _rows(uow: SqlAlchemyUnitOfWork) -> list[RowMapping]:
    """The log as it is in the table — read on a connection of the other stack's, so what
    is asserted is the row and not the ORM's own reading of what it just wrote."""
    with uow:
        return list(uow.connection().execute(select(usage_records)).mappings())


class TestAdd:
    def test_a_record_is_appended_with_every_field(
        self, django_uow: DjangoUnitOfWork, repo: DjangoUsageRepo, uow: SqlAlchemyUnitOfWork
    ) -> None:
        record = make_record(client_id="cli-1", usage=make_usage(120, 30), downgraded=True)

        with django_uow:
            repo.add(record)

        [row] = _rows(uow)
        assert row["id"] == record.id
        assert (row["request_id"], row["client_id"], row["subject"]) == ("req-1", "cli-1", "cli-1")
        assert (row["provider"], row["model"]) == ("anthropic", "claude-haiku-4-5")
        assert (row["input_tokens"], row["output_tokens"], row["latency_ms"]) == (120, 30, 900)
        assert (row["downgraded"], row["failed_over"]) == (True, False)
        assert row["created_at"] == record.created_at

    def test_the_same_record_twice_is_one_row(
        self, django_uow: DjangoUnitOfWork, repo: DjangoUsageRepo, uow: SqlAlchemyUnitOfWork
    ) -> None:
        # A transaction retried after a conflict inserts the record again: redelivery, not
        # a defect, absorbed by `ON CONFLICT DO NOTHING`.
        record = make_record()

        with django_uow:
            repo.add(record)
        with django_uow:
            repo.add(record)

        assert len(_rows(uow)) == 1

    def test_a_call_outside_a_unit_of_work_is_refused(self, repo: DjangoUsageRepo) -> None:
        """What the ORM would otherwise do silently: insert in a transaction of its own, on
        a connection nobody gives back."""
        with pytest.raises(RuntimeError, match="no active transaction"):
            repo.add(make_record())
