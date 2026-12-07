"""A driver error is one of exactly three storage failures, whichever stack wrapped it.

Built from bare psycopg errors rather than a live database: what is under test is the
classification, and the mapping from an error class to a reaction is the same whether the
connection was real. SQLAlchemy hands the driver's exception over as `.orig`, Django as the
`__cause__` of its own, and both stacks' libraries ask here — so one failure is the same
type under either.
"""

from __future__ import annotations

import psycopg.errors
import pytest

from holahost_db import (
    ConcurrentUpdateError,
    IntegrityError,
    StorageUnavailableError,
    classify_driver_error,
)


class TestConcurrencyFailures:
    """Class 40 and its lock-wait sibling: the transaction is already gone, so the caller
    may re-run the whole thing."""

    @pytest.mark.parametrize(
        "orig",
        [
            psycopg.errors.SerializationFailure(),
            psycopg.errors.DeadlockDetected(),
            psycopg.errors.QueryCanceled(),
        ],
        ids=["serialization failure", "deadlock", "lock-wait timeout"],
    )
    def test_it_is_retryable(self, orig: Exception) -> None:
        assert classify_driver_error(orig) is ConcurrentUpdateError

    def test_a_lock_wait_timeout_is_not_reported_as_unavailable(self) -> None:
        # `QueryCanceled` is what `lock_timeout` produces, and reading it as "the database
        # is down" would turn an ordinary contended write into a 500 instead of a retry.
        assert classify_driver_error(psycopg.errors.QueryCanceled()) is not StorageUnavailableError


class TestIntegrityFailures:
    """Class 23 and the RLS rejection: a defect, never retried."""

    @pytest.mark.parametrize(
        "orig",
        [
            psycopg.errors.UniqueViolation(),
            psycopg.errors.ForeignKeyViolation(),
            psycopg.errors.CheckViolation(),
        ],
        ids=["unique", "foreign key", "check"],
    )
    def test_a_constraint_violation_is_a_defect(self, orig: Exception) -> None:
        assert classify_driver_error(orig) is IntegrityError

    def test_an_rls_rejection_is_a_defect_too(self) -> None:
        # A `WITH CHECK` rejection surfaces as InsufficientPrivilege. It belongs with the
        # constraint violations: the row the statement was about to write was refused, and
        # retrying writes the same row again.
        assert classify_driver_error(psycopg.errors.InsufficientPrivilege()) is IntegrityError


class TestUnavailability:
    def test_an_unclassified_driver_error_is_unavailable(self) -> None:
        assert classify_driver_error(psycopg.errors.OperationalError()) is StorageUnavailableError

    def test_a_wrapper_that_carried_no_driver_error_is_unavailable(self) -> None:
        # Nothing more is known about it than that the call failed.
        assert classify_driver_error(None) is StorageUnavailableError

    def test_an_error_that_is_not_the_driver_s_is_unavailable(self) -> None:
        assert classify_driver_error(RuntimeError("a pool gave up")) is StorageUnavailableError
