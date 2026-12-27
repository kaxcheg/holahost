"""The session every connection of the platform starts with — one string for both stacks."""

from __future__ import annotations

from holahost_db import (
    DEFAULT_LOCK_TIMEOUT_MS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    TRANSACTION_ISOLATION,
    session_options,
)

# libpq splits `options` on spaces; the one inside the level's name is escaped.
_READ_COMMITTED = r"-c default_transaction_isolation=read\ committed"


def test_a_serving_session_is_in_utc_read_committed_with_both_timeouts() -> None:
    assert session_options() == (
        f"-c timezone=UTC {_READ_COMMITTED} "
        f"-c statement_timeout={DEFAULT_STATEMENT_TIMEOUT_MS} "
        f"-c lock_timeout={DEFAULT_LOCK_TIMEOUT_MS}"
    )


def test_a_service_may_set_its_own_timeouts() -> None:
    options = session_options(statement_timeout_ms=100, lock_timeout_ms=50)

    assert options == (
        f"-c timezone=UTC {_READ_COMMITTED} -c statement_timeout=100 -c lock_timeout=50"
    )


def test_a_migration_run_is_not_timed_and_still_read_committed() -> None:
    # DDL that legitimately runs long must not be cut off.
    assert session_options(statement_timeout_ms=None, lock_timeout_ms=None) == (
        f"-c timezone=UTC {_READ_COMMITTED}"
    )


def test_the_isolation_is_read_committed() -> None:
    # Named, not left to the server's default: a database or a role can be given another,
    # and what the platform's adapters promise rests on this one.
    assert TRANSACTION_ISOLATION == "read committed"


def test_the_lock_wait_is_the_tighter_of_the_two() -> None:
    # Queueing behind someone else's transaction fails fast, as a retryable error, before
    # the statement itself is given up on.
    assert DEFAULT_LOCK_TIMEOUT_MS < DEFAULT_STATEMENT_TIMEOUT_MS
