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
    either stack. ``None`` leaves a timeout unset — for a migration run, whose DDL may
    legitimately run long and must not be cut off.
    """
    options = [f"-c timezone={SESSION_TIME_ZONE}"]
    if statement_timeout_ms is not None:
        options.append(f"-c statement_timeout={statement_timeout_ms}")
    if lock_timeout_ms is not None:
        options.append(f"-c lock_timeout={lock_timeout_ms}")
    return " ".join(options)
