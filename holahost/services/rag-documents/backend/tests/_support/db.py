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

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from holahost_sqlalchemy import SqlAlchemyUnitOfWork

from application.ports.owner_scope import OwnerScope
from application.ports.uow import UnitOfWork
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy.engine import build_engine

AsOwner = Callable[[str], AbstractContextManager[None]]
"""`with as_owner("user-1"):` — what an adapter test opens its transactions with."""


def build_test_uow(database_url: str, *, pool_size: int = 5) -> SqlAlchemyUnitOfWork:
    """Build a UoW with its own freshly-built `Engine` from a raw DSN."""
    return SqlAlchemyUnitOfWork(build_engine(database_url, pool_size=pool_size))


@contextmanager
def owner_transaction(uow: UnitOfWork, scope: OwnerScope, owner: str) -> Iterator[None]:
    """One transaction scoped to `owner`, the way a use case opens each of its own.

    The adapters know no owner, so a test of one has to do what the use case does first.
    Either stack's: the unit of work and the scope are the ports.
    """
    with uow:
        scope.bind(OwnerSubject(owner))
        yield
