"""How a serving process holds its Postgres connections — the numbers both stacks obey.

Each persistence stack has a pool of its own and its own way to configure a session. What
they configure them *to* is here, so that switching a service's stack changes neither how
many connections one process may hold against the same Postgres nor how long a statement
may run.
"""

from __future__ import annotations

DEFAULT_STATEMENT_TIMEOUT_MS = 5_000
"""Without it a runaway query holds a pooled connection until the client gives up."""

DEFAULT_LOCK_TIMEOUT_MS = 2_000
"""`lock_timeout` is the tighter of the two deliberately. Waiting on a row lock is queueing
behind someone else's transaction, so failing fast turns a pile-up into retryable errors
instead of a pool exhausted by waiters — and both surface as `ConcurrentUpdateError`,
which the retry helper is built for."""

DEFAULT_POOL_MAX_CONNECTIONS = 15
"""The most connections one serving process holds, whichever stack's pool holds them."""

DEFAULT_POOL_TIMEOUT_SECONDS = 30.0
"""How long a request waits for a connection before the pool gives up. It surfaces as
``StorageUnavailableError``."""

TRANSACTION_ISOLATION = "read committed"
"""The isolation every transaction of the platform runs at — named on the session, not left
to the server: a database or a role can be given another default, and the adapters' promises
rest on this one.

READ COMMITTED takes a snapshot per statement. That is what makes a lock taken by a
statement of its own work as the ordering of writers it is meant to be: once the lock is
granted, the next statement sees everything the previous holder committed. Under REPEATABLE
READ the snapshot would come from the transaction's first statement — the owner scope's,
before the wait — so the read after the lock would be stale, and a write to the row the
previous holder changed would fail with a serialization error. SERIALIZABLE adds predicate
locks and their false positives to that: every write path would need a retry loop for
conflicts the lock already rules out. What a service gives up is one snapshot across
statements — a read of two statements can see a commit between them — which is accepted
where it is (a search's ownership check and its vector query), and locked where it is not."""

SESSION_TIME_ZONE = "UTC"
"""Spelt in upper case because that is the spelling Django compares the server's answer
with before deciding whether to set the zone itself, with a query per connection."""


def session_options(
    *,
    statement_timeout_ms: int | None = DEFAULT_STATEMENT_TIMEOUT_MS,
    lock_timeout_ms: int | None = DEFAULT_LOCK_TIMEOUT_MS,
) -> str:
    """The libpq ``options`` a connection of this platform starts its session with.

    Set on the session rather than left to the server default, and the same string under
    either stack: the time zone, the isolation (``TRANSACTION_ISOLATION``) and the two
    timeouts. A setting sent by the client at connection time takes precedence over a
    default set on the database or the role. ``None`` leaves a timeout unset — for a
    migration run, whose DDL may legitimately run long and must not be cut off; its
    isolation is the same.
    """
    # libpq splits `options` on spaces; the one inside the level's name is escaped.
    isolation = TRANSACTION_ISOLATION.replace(" ", "\\ ")
    options = [
        f"-c timezone={SESSION_TIME_ZONE}",
        f"-c default_transaction_isolation={isolation}",
    ]
    if statement_timeout_ms is not None:
        options.append(f"-c statement_timeout={statement_timeout_ms}")
    if lock_timeout_ms is not None:
        options.append(f"-c lock_timeout={lock_timeout_ms}")
    return " ".join(options)
