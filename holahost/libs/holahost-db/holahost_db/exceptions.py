"""The three ways storage fails, as the platform's port contract declares them.

Three types rather than one, and the split is by *reaction*, not by cause: the calling
code does something different with each. That is the whole test for whether a new type is
warranted, and it is why vendor driver errors never reach an application layer — they
carry a taxonomy nobody reacts to.
"""

from __future__ import annotations


class StorageUnavailableError(Exception):
    """The database is unreachable, short of resources, or shutting down — something that
    goes away by itself.

    Retrying inside the same request is pointless — callers propagate this up rather than
    loop on it.
    """


class ConcurrentUpdateError(Exception):
    """A deadlock, a serialization failure, or a lock-wait or statement timeout rolled back
    the transaction.

    The database rolled it back, not application code, so each retry starts from fresh
    state rather than repeating the same conflict — the caller may retry the whole
    transaction a bounded number of times.
    """


class IntegrityError(Exception):
    """The database refused what it was sent: a uniqueness, foreign-key or check
    constraint, a row-level-security ``WITH CHECK``, data it cannot take, a statement it
    cannot run.

    A defect: entity invariants, validation or a lock should have prevented it before it
    reached storage, and the same statement is refused again. Not retried. Where a key
    conflict is a *normal* outcome — a redelivery, an idempotent insert — the
    implementation is expected to absorb it (``ON CONFLICT``) rather than let this reach
    the caller.
    """
