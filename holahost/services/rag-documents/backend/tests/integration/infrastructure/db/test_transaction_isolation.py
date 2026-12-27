"""Every transaction of the service runs at READ COMMITTED, whichever stack opened it.

Named on the session (`holahost_db.TRANSACTION_ISOLATION`, in the options every connection
starts with), so a database or a role given another default does not change it — which is
what this module gives the database before it looks. The document's lock rests on it: the
read after the lock is a statement of its own and sees what the previous holder committed
(`infrastructure/db/*/documents_repo.py`, `_hold`).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import create_engine, text

from infrastructure.db.sqlalchemy.engine import build_engine

pytestmark = pytest.mark.integration

_SHOW = "SHOW transaction_isolation"


@pytest.fixture
def serializable_by_default(superuser_dsn: str) -> Iterator[None]:
    """The database's own default set to another level for the test's sessions — and a
    session opened without the platform's options shown to take it, so that what the
    test reads is the options' doing and not the server's default."""
    engine = create_engine(superuser_dsn, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        connection.execute(
            text(f'ALTER DATABASE "{database}" SET default_transaction_isolation = serializable')
        )
    try:
        control = create_engine(superuser_dsn)
        try:
            with control.begin() as connection:
                assert connection.execute(text(_SHOW)).scalar_one() == "serializable"
        finally:
            control.dispose()
        yield
    finally:
        with engine.connect() as connection:
            connection.execute(
                text(f'ALTER DATABASE "{database}" RESET default_transaction_isolation')
            )
        engine.dispose()


@pytest.mark.usefixtures("serializable_by_default")
class TestATransactionOfTheService:
    def test_on_the_sqlalchemy_stack_is_read_committed(self, pg_dsn: str) -> None:
        # The engine both the application and the worker build, with fresh connections.
        engine = build_engine(pg_dsn)
        try:
            uow = SqlAlchemyUnitOfWork(engine)
            with uow:
                level = uow.connection().execute(text(_SHOW)).scalar_one()
        finally:
            engine.dispose()

        assert level == "read committed"

    def test_on_the_django_stack_is_read_committed(self, django_app: Any) -> None:
        # A fresh connection made with exactly what Django hands the driver: its pool may
        # hold sessions opened before the database's default was changed.
        del django_app  # depended on for the settings it configures
        from django.db import connection

        with (
            psycopg.connect(**connection.get_connection_params()) as session,
            session.transaction(),
        ):
            level = session.execute(_SHOW).fetchone()

        assert level == ("read committed",)
