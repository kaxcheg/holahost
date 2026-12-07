"""A psycopg error -> one of the three storage failures. The classification, and only that.

One mapping for the whole platform, whichever persistence stack raised the error: each
stack's library wraps its own calls (``translate_db_errors`` of ``holahost_sqlalchemy`` and
of ``holahost_django``) and asks here what the driver's error is. A retryable failure under
one stack therefore cannot be a 500 under the other, and nothing below the application
layer lets a driver or ORM type escape upward.
"""

from __future__ import annotations

import psycopg.errors

from holahost_db.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    StorageUnavailableError,
)

# Class 40 (Transaction Rollback): the transaction is already gone, so retrying the whole
# `with uow:` block is the correct response. `QueryCanceled` covers a lock-wait timeout
# cancellation, which belongs in the same bucket for the same reason.
_CONCURRENCY_ERRORS: tuple[type[Exception], ...] = (
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
    psycopg.errors.QueryCanceled,
)
# Class 23 (Integrity Constraint Violation): entity invariants or a row lock should have
# prevented this — a defect, never retried. `InsufficientPrivilege` is here rather than
# with the failures because that is how a row-level-security `WITH CHECK` rejection
# surfaces: the statement was refused on the data it was about to write.
_INTEGRITY_ERRORS: tuple[type[Exception], ...] = (
    psycopg.errors.UniqueViolation,
    psycopg.errors.ForeignKeyViolation,
    psycopg.errors.CheckViolation,
    psycopg.errors.InsufficientPrivilege,
)


def classify_driver_error(
    orig: BaseException | None,
) -> type[ConcurrentUpdateError] | type[IntegrityError] | type[StorageUnavailableError]:
    """Which of the three storage failures a psycopg error is.

    The classification itself, apart from whichever library wrapped the error on its way
    up: SQLAlchemy hands the driver's exception over as ``DBAPIError.orig``, Django as the
    ``__cause__`` of its own.

    ``None`` — a wrapper that carried no driver error — is unavailable storage: nothing
    more is known about it than that the call failed.

    Returns the type, for the caller to raise ``from`` the error it caught:

    - ``ConcurrentUpdateError``: serialization failure, deadlock, or a lock-wait
      statement-timeout cancellation — the caller may retry the whole transaction.
    - ``IntegrityError``: uniqueness/FK/check violation, or an RLS policy rejection — a
      defect; do not retry.
    - ``StorageUnavailableError``: connection lost, or any other driver-level failure —
      retrying in-request is pointless.
    """
    if isinstance(orig, _CONCURRENCY_ERRORS):
        return ConcurrentUpdateError
    if isinstance(orig, _INTEGRITY_ERRORS):
        return IntegrityError
    return StorageUnavailableError
