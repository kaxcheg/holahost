"""The Django unit of work against a real Postgres.

`holahost-django` owns the class and covers what can be checked without a database;
commit, rollback, the pool and the re-entrancy a use case's pre-check-then-locked-write
depends on are only observable against one, and this service is where a container is
already running — the same arrangement as `sqlalchemy/test_unit_of_work.py`.
"""

from __future__ import annotations

import threading
from typing import Any, cast

import pytest
from django.db import connections
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp

pytestmark = pytest.mark.integration

_SET_OWNER = "SELECT set_config('app.current_owner', 'o', true)"
# Under the document's lock, taken by the same statement before its row is written: the
# suite's database refuses a write without it (`tests/_support/lock_invariant.py`). Keyed
# as the adapters key it — the bound owner, `o`, and the identifier.
_INSERT_DOCUMENT = (
    "WITH held AS (SELECT pg_advisory_xact_lock("
    "hashtextextended('o 8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b', 0))) "
    "INSERT INTO documents (id, owner_subject, name, mime_type, chunk_count, "
    "created_at, updated_at) SELECT '8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b'::uuid, 'o', 'n', "
    "'text/plain', 1, now(), now() FROM held"
)
_COUNT_DOCUMENTS = "SELECT count(*) FROM documents"


@pytest.fixture
def uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    del django_app  # depended on for what it sets up, not for the application
    return DjangoUnitOfWork()


def _execute(uow: DjangoUnitOfWork, sql: str) -> None:
    with uow.connection().cursor() as cursor:
        cursor.execute(sql)


def _scalar(uow: DjangoUnitOfWork, sql: str) -> object:
    with uow.connection().cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def _count_documents(uow: DjangoUnitOfWork) -> object:
    with uow:
        _execute(uow, _SET_OWNER)  # RLS hides every row from an unbound transaction
        return _scalar(uow, _COUNT_DOCUMENTS)


def test_commits_on_clean_exit(uow: DjangoUnitOfWork) -> None:
    with uow:
        _execute(uow, _SET_OWNER)  # RLS WITH CHECK needs this bound
        _execute(uow, _INSERT_DOCUMENT)

    assert _count_documents(uow) == 1


def test_rolls_back_on_exception(uow: DjangoUnitOfWork) -> None:
    with pytest.raises(ValueError), uow:
        _execute(uow, _SET_OWNER)
        _execute(uow, _INSERT_DOCUMENT)
        raise ValueError("boom")

    assert _count_documents(uow) == 0


def test_an_explicit_commit_inside_the_block_is_durable(uow: DjangoUnitOfWork) -> None:
    """The port has `commit()`; under `transaction.atomic()` Django would forbid it, which
    is why the unit of work manages the transaction itself."""
    with pytest.raises(ValueError), uow:
        _execute(uow, _SET_OWNER)
        _execute(uow, _INSERT_DOCUMENT)
        uow.commit()
        raise ValueError("after the commit")

    assert _count_documents(uow) == 1


def test_an_explicit_rollback_discards_the_work_so_far(uow: DjangoUnitOfWork) -> None:
    with uow:
        _execute(uow, _SET_OWNER)
        _execute(uow, _INSERT_DOCUMENT)
        uow.rollback()

    assert _count_documents(uow) == 0


def test_reentrant_across_sequential_blocks(uow: DjangoUnitOfWork) -> None:
    with uow:
        pass
    with uow:
        pass  # second, independent transaction on the same instance — must not raise


def test_the_owner_binding_does_not_outlive_its_transaction(uow: DjangoUnitOfWork) -> None:
    """The pool hands a connection one block used to a later one. What
    `set_config(..., true)` bound has to be gone by then, or one request would read with
    the previous caller's identity.

    Every block checks before it binds, so every reuse is checked; the count at the end
    is what says a connection *was* reused, and the checks were not vacuous."""
    blocks_per_backend: dict[object, int] = {}
    for _ in range(10):
        with uow:
            leftover = _scalar(uow, "SELECT current_setting('app.current_owner', true)")
            backend = _scalar(uow, "SELECT pg_backend_pid()")
            assert leftover in (None, ""), f"backend {backend} still carries {leftover!r}"
            _execute(uow, _SET_OWNER)
            blocks_per_backend[backend] = blocks_per_backend.get(backend, 0) + 1

    assert max(blocks_per_backend.values()) > 1, "the pool never reused a connection"


def test_the_connection_goes_back_to_the_pool_between_blocks(uow: DjangoUnitOfWork) -> None:
    """Between two blocks a use case may spend seconds on a parse or an embedding; a
    connection held across that is one fewer for every other request."""
    # `cast`: the pool is the Postgres backend's own; the type `connections` hands out is
    # the base wrapper, which has none.
    pool = cast(Any, connections["default"]).pool
    assert pool is not None

    with uow:
        held = pool.get_stats()["pool_available"]
    released = pool.get_stats()["pool_available"]

    assert released == held + 1


def test_a_second_unit_of_work_on_the_same_thread_is_refused(uow: DjangoUnitOfWork) -> None:
    """Django's connection belongs to the thread, so a second unit of work opened inside
    the first would be the same transaction — and would commit the first one's work on
    its own exit."""
    with uow, pytest.raises(RuntimeError, match="already inside a transaction"):
        DjangoUnitOfWork().__enter__()


def test_a_unit_of_work_that_was_refused_opens_once_the_thread_is_free(
    uow: DjangoUnitOfWork,
) -> None:
    """A block that did not open leaves nothing behind in the object that tried: no exit
    follows a failed enter, so the enter itself takes back what it had marked."""
    refused = DjangoUnitOfWork()
    with uow, pytest.raises(RuntimeError, match="already inside a transaction"):
        refused.__enter__()

    with refused:
        assert refused.connection().get_autocommit() is False


def test_the_platform_s_timeouts_are_set_on_the_session(uow: DjangoUnitOfWork) -> None:
    with uow:
        statement_timeout = _scalar(uow, "SHOW statement_timeout")
        lock_timeout = _scalar(uow, "SHOW lock_timeout")
        time_zone = _scalar(uow, "SHOW timezone")

    assert (statement_timeout, lock_timeout, time_zone) == ("5s", "2s", "UTC")


def test_each_thread_has_a_transaction_of_its_own(uow: DjangoUnitOfWork) -> None:
    """Under ASGI every request runs on its own thread. A row one thread has written and
    not committed must be invisible to another — two transactions, not one shared."""
    seen_by_other_thread: list[object] = []

    def count_in_another_thread() -> None:
        other = DjangoUnitOfWork()
        seen_by_other_thread.append(_count_documents(other))

    with uow:
        _execute(uow, _SET_OWNER)
        _execute(uow, _INSERT_DOCUMENT)
        thread = threading.Thread(target=count_in_another_thread)
        thread.start()
        thread.join()

    assert seen_by_other_thread == [0]
    assert _count_documents(uow) == 1
