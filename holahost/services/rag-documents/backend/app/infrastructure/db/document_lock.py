"""The statement that takes a document's lock — one text for both stacks' repositories.

The two stacks have to wait on each other (an upload one stack's application accepted is
indexed by whichever stack's worker takes the task), so they derive the lock from the same
values by the same function. Kept here, neither stack's, so that it cannot drift between
them; each stack fills in the identifier with its own driver's placeholder.

The key is the owner the transaction is bound to (row-level security's setting) and the
document's identifier together, not the identifier alone. Another owner who knows the
identifier sees no document — row-level security — and, keyed so, takes a lock of their
own: their read or delete neither waits on the owner's writes nor holds them up. The owner
is read from the transaction's binding rather than passed in, so the key is the one the
transaction's reads and writes are scoped by; an unbound transaction keys on the empty
owner, and reads and writes nothing anyway.
"""

from __future__ import annotations

from holahost_db import DEFAULT_OWNER_SETTING


def lock_document_statement(placeholder: str) -> str:
    """`SELECT pg_advisory_xact_lock(...)` for the document whose identifier the driver
    binds at `placeholder` (`:id` for SQLAlchemy, `%s` for Django), held until the
    transaction ends."""
    return (
        "SELECT pg_advisory_xact_lock(hashtextextended("
        f"coalesce(current_setting('{DEFAULT_OWNER_SETTING}', true), '') || ' ' || {placeholder},"
        " 0))"
    )
