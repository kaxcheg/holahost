"""The session every connection of the platform starts with — one string for both stacks."""

from __future__ import annotations

from holahost_db import (
    DEFAULT_LOCK_TIMEOUT_MS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    session_options,
)


def test_a_serving_session_is_in_utc_with_both_timeouts() -> None:
    assert session_options() == (
        f"-c timezone=UTC -c statement_timeout={DEFAULT_STATEMENT_TIMEOUT_MS} "
        f"-c lock_timeout={DEFAULT_LOCK_TIMEOUT_MS}"
    )


def test_a_service_may_set_its_own_timeouts() -> None:
    options = session_options(statement_timeout_ms=100, lock_timeout_ms=50)

    assert options == "-c timezone=UTC -c statement_timeout=100 -c lock_timeout=50"


def test_a_migration_run_is_not_timed() -> None:
    # DDL that legitimately runs long must not be cut off.
    assert session_options(statement_timeout_ms=None, lock_timeout_ms=None) == "-c timezone=UTC"


def test_the_lock_wait_is_the_tighter_of_the_two() -> None:
    # Queueing behind someone else's transaction fails fast, as a retryable error, before
    # the statement itself is given up on.
    assert DEFAULT_LOCK_TIMEOUT_MS < DEFAULT_STATEMENT_TIMEOUT_MS
