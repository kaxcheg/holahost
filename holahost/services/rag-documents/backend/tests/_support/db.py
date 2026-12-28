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

import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import create_engine, text

from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.uow import UnitOfWork
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy.engine import build_engine

AsOwner = Callable[[str], AbstractContextManager[None]]
"""`with as_owner("user-1"):` — what an adapter test opens its transactions with."""


def hold(documents_repo: DocumentsRepo, *document_ids: DocumentId) -> None:
    """Take the documents' locks in the open transaction, as a use case does before it
    writes a document or its files — which the suite's database refuses without them
    (`tests/_support/lock_invariant.py`). Either stack's repository."""
    for document_id in document_ids:
        documents_repo.get(document_id, lock=True)


def build_test_uow(database_url: str, *, pool_size: int = 5) -> SqlAlchemyUnitOfWork:
    """Build a UoW with its own freshly-built `Engine` from a raw DSN."""
    return SqlAlchemyUnitOfWork(build_engine(database_url, pool_size=pool_size))


def await_blocked_advisory_lock(dsn: str, *, timeout: float = 5.0) -> bool:
    """Whether some session came to wait for an advisory lock within `timeout` seconds.

    How a test learns that a read is *waiting* for a document another transaction holds,
    without guessing at it from a sleep: Postgres lists the wait itself, in `pg_locks`. A
    test's own two sessions are the only ones that take such a lock while it runs.
    """
    engine = create_engine(dsn, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                awaited = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                    )
                ).scalar_one()
                if awaited:
                    return True
                time.sleep(0.02)
            return False
    finally:
        engine.dispose()


@contextmanager
def owner_transaction(uow: UnitOfWork, scope: OwnerScope, owner: str) -> Iterator[None]:
    """One transaction scoped to `owner`, the way a use case opens each of its own.

    The adapters know no owner, so a test of one has to do what the use case does first.
    Either stack's: the unit of work and the scope are the ports.
    """
    with uow:
        scope.bind(OwnerSubject(owner))
        yield
