"""A driver error is one of exactly three storage failures, whichever stack wrapped it.

Built from bare psycopg errors rather than a live database: what is under test is the
classification, and the mapping from an error class to a reaction is the same whether the
connection was real. SQLAlchemy hands the driver's exception over as `.orig`, Django as the
`__cause__` of its own, and both stacks' libraries ask here — so one failure is the same
type under either.

By SQLSTATE, and "the database is away" only where it can be: a failure that is not is a
defect, which a caller that waits the database out would otherwise wait for for ever.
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
    """Class 40 and the two timeouts: the transaction is already gone, so the caller may
    re-run the whole thing."""

    @pytest.mark.parametrize(
        "orig",
        [
            psycopg.errors.SerializationFailure(),
            psycopg.errors.DeadlockDetected(),
            psycopg.errors.LockNotAvailable(),
            psycopg.errors.QueryCanceled(),
        ],
        ids=["serialization failure", "deadlock", "lock_timeout", "statement_timeout"],
    )
    def test_it_is_retryable(self, orig: Exception) -> None:
        assert classify_driver_error(orig) is ConcurrentUpdateError


class TestDefects:
    """Anything the database refused for what it was sent: the same statement is refused
    again, so it is never retried."""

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

    @pytest.mark.parametrize(
        "orig",
        [
            psycopg.errors.StringDataRightTruncation(),
            psycopg.errors.CharacterNotInRepertoire(),
            psycopg.errors.UndefinedTable(),
            psycopg.errors.ProgramLimitExceeded(),
            psycopg.errors.InFailedSqlTransaction(),
            psycopg.errors.FeatureNotSupported(),
            psycopg.errors.RaiseException(),
            psycopg.errors.InternalError_(),
        ],
        ids=[
            "data: too long",
            "data: a character it cannot store",
            "a table that is not there",
            "a program limit",
            "a failed transaction used on",
            "not supported",
            "raised by a function",
            "internal",
        ],
    )
    def test_any_other_refusal_is_a_defect(self, orig: Exception) -> None:
        # Read as "the database is away", each would be waited out for as long as a caller
        # waits — for ever, for the worker's retries.
        assert classify_driver_error(orig) is IntegrityError


class TestUnavailability:
    """Only what goes away by itself: the connection, the server's resources, an operator
    or the system intervening."""

    @pytest.mark.parametrize(
        "orig",
        [
            psycopg.errors.ConnectionFailure(),
            psycopg.errors.AdminShutdown(),
            psycopg.errors.CannotConnectNow(),
            psycopg.errors.TooManyConnections(),
            psycopg.errors.DiskFull(),
            psycopg.errors.IoError(),
        ],
        ids=[
            "connection lost",
            "server shut down",
            "server starting up",
            "too many connections",
            "disk full",
            "I/O error",
        ],
    )
    def test_it_is_unavailable(self, orig: Exception) -> None:
        assert classify_driver_error(orig) is StorageUnavailableError

    def test_a_driver_error_the_server_never_answered_is_unavailable(self) -> None:
        # No SQLSTATE: the connection could not be made, or broke before an answer.
        assert classify_driver_error(psycopg.errors.OperationalError()) is StorageUnavailableError

    def test_a_wrapper_that_carried_no_driver_error_is_unavailable(self) -> None:
        # Nothing more is known about it than that the call failed.
        assert classify_driver_error(None) is StorageUnavailableError

    def test_an_error_that_is_not_the_driver_s_is_unavailable(self) -> None:
        assert classify_driver_error(RuntimeError("a pool gave up")) is StorageUnavailableError
