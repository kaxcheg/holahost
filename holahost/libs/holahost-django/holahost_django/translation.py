"""Django's database errors -> the three-type storage contract.

Deliberately no more than a way of *reaching* the driver's error: Django re-raises a
psycopg exception as one of its own with the original as ``__cause__``, where SQLAlchemy
keeps it as ``.orig``. What the error then **is** — retryable, a defect, or unavailable
storage — is asked of ``holahost_db.classify_driver_error`` under both stacks, so the same
failure cannot be a retry under one and a 500 under the other.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from django.db import Error as DjangoDatabaseError
from holahost_db import classify_driver_error


@contextmanager
def translate_db_errors() -> Iterator[None]:
    """Wrap one database call, translating Django's errors to the three-type contract.

    Raises — which one, as ``holahost_db.classify_driver_error`` decides:
        ConcurrentUpdateError: the transaction was rolled back over a conflict or a
            timeout — the caller may retry it whole.
        IntegrityError: the database refused what it was sent — a defect; do not retry.
        StorageUnavailableError: the database is away, the pool is exhausted, or Django
            reports a failure with no driver error behind it — retrying in-request is
            pointless.
    """
    try:
        yield
    except DjangoDatabaseError as e:
        # `django.db.Error` is the root of everything the backend wrapper raises. An error
        # Django raised by itself — a query attempted in a transaction it already marked
        # broken — has no cause, and is classed with the failures.
        raise classify_driver_error(e.__cause__) from e
    except psycopg.Error as e:
        # Not reachable through the ORM, whose every call passes Django's wrapper. Here for
        # the one path that does not: a raw driver call made on the wrapped connection.
        raise classify_driver_error(e) from e
