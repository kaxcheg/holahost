"""Real (non-fake) database-adapter test helpers.

Unlike `fakes.py`'s in-memory port doubles, this builds an actual
`SqlAlchemyUnitOfWork` against a real DSN — for tests that exercise a SQLAlchemy adapter
itself (unit-level error-translation checks) or the integration suite's fixtures.
Test-only: the composition root never needs this — it shares one `Engine` per
process and calls `SqlAlchemyUnitOfWork(engine)` directly
(`interface.fastapi.dependencies.get_engine`/`get_uow`). The Django adapters need no
counterpart: a `DjangoUnitOfWork()` takes its connection from Django itself.
"""

from __future__ import annotations

from holahost_sqlalchemy import SqlAlchemyUnitOfWork

from infrastructure.db.sqlalchemy.engine import build_engine


def build_test_uow(database_url: str, *, pool_size: int = 5) -> SqlAlchemyUnitOfWork:
    """Build a UoW with its own freshly-built `Engine` from a raw DSN."""
    return SqlAlchemyUnitOfWork(build_engine(database_url, pool_size=pool_size))
