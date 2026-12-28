"""SQLAlchemy's errors -> the three-type storage contract.

Deliberately no more than a way of *reaching* the driver's error: SQLAlchemy keeps the
psycopg exception as ``DBAPIError.orig``, where Django re-raises it as one of its own with
the original as ``__cause__``. What the error then **is** — retryable, a defect, or
unavailable storage — is asked of ``holahost_db.classify_driver_error`` under both stacks,
so the same failure cannot be a retry under one and a 500 under the other.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from holahost_db import StorageUnavailableError, classify_driver_error
from sqlalchemy.exc import DBAPIError, SQLAlchemyError


@contextmanager
def translate_db_errors() -> Iterator[None]:
    """Wrap one database call, translating SQLAlchemy's errors to the three-type contract.

    Raises — which one, as ``holahost_db.classify_driver_error`` decides:
        ConcurrentUpdateError: the transaction was rolled back over a conflict or a
            timeout — the caller may retry it whole.
        IntegrityError: the database refused what it was sent — a defect; do not retry.
        StorageUnavailableError: the database is away, the pool is exhausted, or a
            pool-internal connection-invalidation signal — retrying in-request is
            pointless.
    """
    try:
        yield
    except DBAPIError as e:
        # `DBAPIError` covers execution-time and connection-time driver failures alike,
        # but not everything SQLAlchemy raises — see below.
        raise classify_driver_error(e.orig) from e
    except SQLAlchemyError as e:
        # The catch-all `DBAPIError` does not reach: a pool checkout timeout and a
        # connection-invalidation signal are direct `SQLAlchemyError` subclasses. None
        # carries an `.orig` to classify further; all mean "the storage layer failed".
        raise StorageUnavailableError from e
