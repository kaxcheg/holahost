"""A psycopg error -> one of the three storage failures. The classification, and only that.

One mapping for the whole platform, whichever persistence stack raised the error: each
stack's library wraps its own calls (``translate_db_errors`` of ``holahost_sqlalchemy`` and
of ``holahost_django``) and asks here what the driver's error is. A retryable failure under
one stack therefore cannot be a 500 under the other, and nothing below the application
layer lets a driver or ORM type escape upward.

By SQLSTATE, and "the database is away" only where it can be: a caller may wait that out —
the worker retries it for as long as it lasts — so a failure that repeats must not land
there. Everything the server refused for what it was sent is a defect.
"""

from __future__ import annotations

import psycopg

from holahost_db.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    StorageUnavailableError,
)

# Class 40 (Transaction Rollback), and the two timeouts: `lock_timeout` (55P03) and
# `statement_timeout` (57014). The transaction is already gone, cut short rather than
# refused, so re-running it whole can go through.
_CONFLICT_CLASS = "40"
_TIMEOUTS = frozenset({"55P03", "57014"})

# What goes away by itself: the connection (08), the server's resources (53 — out of
# connections, memory or disk), an operator or a crash shutting it down (57), the system
# under it (58).
_AWAY_CLASSES = frozenset({"08", "53", "57", "58"})


def classify_driver_error(
    orig: BaseException | None,
) -> type[ConcurrentUpdateError] | type[IntegrityError] | type[StorageUnavailableError]:
    """Which of the three storage failures a psycopg error is.

    The classification itself, apart from whichever library wrapped the error on its way
    up: SQLAlchemy hands the driver's exception over as ``DBAPIError.orig``, Django as the
    ``__cause__`` of its own.

    Returns the type, for the caller to raise ``from`` the error it caught:

    - ``ConcurrentUpdateError``: a serialization failure, a deadlock, or a lock-wait or
      statement timeout — the caller may retry the whole transaction.
    - ``StorageUnavailableError``: the connection, the server's resources, a shutdown or
      the system under it (classes 08, 53, 57, 58); an error the server never answered
      (no SQLSTATE); or ``None`` and anything not the driver's — nothing more is known
      about it than that the call failed. Retrying in-request is pointless.
    - ``IntegrityError``: everything else the server refused — a constraint, a
      row-level-security ``WITH CHECK``, data it cannot take (class 22), a statement it
      cannot run (class 42), an internal error. A defect: the same statement is refused
      again, so it is never retried.
    """
    sqlstate = orig.sqlstate if isinstance(orig, psycopg.Error) else None
    if sqlstate is None:
        return StorageUnavailableError
    if sqlstate in _TIMEOUTS or sqlstate.startswith(_CONFLICT_CLASS):
        return ConcurrentUpdateError
    if sqlstate[:2] in _AWAY_CLASSES:
        return StorageUnavailableError
    return IntegrityError
