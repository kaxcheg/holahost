"""The shared unit of work against a real Postgres.

`holahost-db` owns the class and covers what can be checked without a database; commit,
rollback and the re-entrancy a use case's pre-check-then-locked-write depends on are only
observable against one, and this service is where a container is already running.
"""

from __future__ import annotations

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import text

pytestmark = pytest.mark.integration

_SET_OWNER = text("SET LOCAL app.current_owner = 'o'")
# Under the document's lock, taken by the same statement before its row is written: the
# suite's database refuses a write without it (`tests/_support/lock_invariant.py`). Keyed
# as the adapters key it — the bound owner, `o`, and the identifier.
_INSERT_DOCUMENT = text(
    "WITH held AS (SELECT pg_advisory_xact_lock("
    "hashtextextended('o 8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b', 0))) "
    "INSERT INTO documents (id, owner_subject, name, mime_type, chunk_count, "
    "created_at, updated_at) SELECT '8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b'::uuid, 'o', 'n', "
    "'text/plain', 1, now(), now() FROM held"
)
_COUNT_DOCUMENTS = text("SELECT count(*) FROM documents")


def test_commits_on_clean_exit(uow: SqlAlchemyUnitOfWork) -> None:
    with uow:
        assert uow.active_connection is not None
        uow.active_connection.execute(_SET_OWNER)  # RLS WITH CHECK needs this bound
        uow.active_connection.execute(_INSERT_DOCUMENT)
    with uow:
        assert uow.active_connection is not None
        uow.active_connection.execute(_SET_OWNER)
        count = uow.active_connection.execute(_COUNT_DOCUMENTS).scalar_one()
    assert count == 1


def test_rolls_back_on_exception(uow: SqlAlchemyUnitOfWork) -> None:
    with pytest.raises(ValueError), uow:
        assert uow.active_connection is not None
        uow.active_connection.execute(_SET_OWNER)
        uow.active_connection.execute(_INSERT_DOCUMENT)
        raise ValueError("boom")
    with uow:
        assert uow.active_connection is not None
        uow.active_connection.execute(_SET_OWNER)
        count = uow.active_connection.execute(_COUNT_DOCUMENTS).scalar_one()
    assert count == 0


def test_reentrant_across_sequential_blocks(uow: SqlAlchemyUnitOfWork) -> None:
    with uow:
        pass
    with uow:
        pass  # second, independent transaction on the same instance — must not raise
