"""Port through which a use case says on whose behalf a transaction acts."""

from __future__ import annotations

from typing import Protocol

from domain.value_objects.owner_subject import OwnerSubject


class OwnerScope(Protocol):
    """Scopes the active transaction to one owner — this service's authorization.

    The decision is the use case's: it knows whose request it is carrying out, and says so
    here. The enforcement is the storage's, on every statement the transaction then runs —
    a row of another owner is not visible to it and cannot be written by it. That is what
    makes another subject's document indistinguishable from one that does not exist,
    without a check in a use case or a filter in a repository.

    A scope, not a check: nothing is refused here, so there is no window between "allowed"
    and the write for the state to change in.
    """

    def bind(self, owner: OwnerSubject) -> None:
        """Scope the active transaction to ``owner``.

        Called as the first statement of **every** transaction that touches a document,
        inside an open unit of work: the scope ends with the transaction that carries it,
        so a second transaction, or a retried one, binds again. A transaction that was
        never scoped sees no rows and can write none — forgetting the call fails closed.

        Concurrency: takes no lock and touches no row.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: the statement was cancelled or the transaction rolled
                back — the whole transaction may be retried.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...
