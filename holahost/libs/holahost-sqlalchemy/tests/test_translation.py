"""SQLAlchemy's errors reach an application layer as one of exactly three types.

Built from synthetic `DBAPIError`s rather than a live database. What a driver error *is*
belongs to `holahost_db.classify_driver_error` and is tested there; what is under test here
is the reaching — that the driver's error is found where SQLAlchemy keeps it, and that the
errors SQLAlchemy raises with no driver error behind them do not escape as vendor types.
"""

from __future__ import annotations

import psycopg.errors
import pytest
from holahost_db import ConcurrentUpdateError, IntegrityError, StorageUnavailableError
from sqlalchemy.exc import DBAPIError, InvalidRequestError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from holahost_sqlalchemy import translate_db_errors


def _dbapi_error(orig: Exception) -> DBAPIError:
    return DBAPIError("SELECT 1", {}, orig)


class TestTheDriverErrorIsFoundWhereSqlAlchemyKeepsIt:
    @pytest.mark.parametrize(
        ("orig", "expected"),
        [
            (psycopg.errors.SerializationFailure(), ConcurrentUpdateError),
            (psycopg.errors.QueryCanceled(), ConcurrentUpdateError),
            (psycopg.errors.UniqueViolation(), IntegrityError),
            (psycopg.errors.InsufficientPrivilege(), IntegrityError),
            (psycopg.errors.OperationalError(), StorageUnavailableError),
        ],
        ids=lambda value: getattr(value, "__name__", type(value).__name__),
    )
    def test_a_wrapped_driver_error_is_one_of_the_three(
        self, orig: Exception, expected: type[Exception]
    ) -> None:
        with pytest.raises(expected), translate_db_errors():
            raise _dbapi_error(orig)

    def test_the_vendor_error_stays_attached_as_the_cause(self) -> None:
        # The contract's type is what the application reacts to; the original is what a
        # person reading the traceback needs.
        wrapped = _dbapi_error(psycopg.errors.DeadlockDetected())

        with pytest.raises(ConcurrentUpdateError) as raised, translate_db_errors():
            raise wrapped

        assert raised.value.__cause__ is wrapped


class TestUnavailability:
    @pytest.mark.parametrize(
        "error",
        [SATimeoutError("pool checkout timed out"), InvalidRequestError("connection invalidated")],
        ids=["pool checkout timeout", "connection invalidated"],
    )
    def test_a_sqlalchemy_error_without_an_orig_is_unavailable(self, error: Exception) -> None:
        # These never reach the `DBAPIError` branch: they are direct `SQLAlchemyError`
        # subclasses with no `.orig` to classify. Without the second `except` they would
        # escape as vendor types into an application layer that declares three.
        with pytest.raises(StorageUnavailableError), translate_db_errors():
            raise error


def test_a_clean_block_passes_through() -> None:
    with translate_db_errors():
        pass


def test_an_unrelated_exception_is_left_alone() -> None:
    # Only storage failures are this module's business — swallowing anything else into
    # `StorageUnavailableError` would hide a defect as an outage.
    with pytest.raises(ValueError), translate_db_errors():
        raise ValueError("not a storage failure")
