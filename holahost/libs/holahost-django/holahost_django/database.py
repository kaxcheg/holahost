"""A Django ``DATABASES`` entry for each of the two Postgres identities.

The identities are the platform's (``holahost_db.AppRoleSettings`` and
``SuperuserSettings``), declared once and read by both persistence stacks; what is here is
their projection into the dictionary Django wants — a pool configured to the numbers
``holahost_db.connection`` sets for every stack. Two functions rather than one with a
flag, for the reason the settings are two models: a serving process must not be able to
end up with the superuser's entry by passing the wrong argument.
"""

from __future__ import annotations

from typing import Any

from django.db import DEFAULT_DB_ALIAS, connections
from holahost_db import (
    DEFAULT_LOCK_TIMEOUT_MS,
    DEFAULT_POOL_MAX_CONNECTIONS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    AppRoleSettings,
    SuperuserSettings,
    session_options,
)

POSTGRES_ENGINE = "django.db.backends.postgresql"


def app_database(
    settings: AppRoleSettings,
    *,
    pool_max_connections: int = DEFAULT_POOL_MAX_CONNECTIONS,
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
) -> dict[str, Any]:
    """The serving process's connection: the unprivileged role, pooled, with timeouts.

    A pool rather than Django's persistent connections, and that is forced by how the
    stack is served: under ASGI a synchronous view runs on a thread created for its
    request, Django's connections are per thread, and ``CONN_MAX_AGE`` therefore keeps
    nothing — every request would open and close a connection of its own.

    The timeouts are the platform's, set on the session rather than left to the server
    default: without them a runaway query holds a pooled connection until the client gives
    up.

    Args:
        settings: ``AppRoleSettings()``.
        pool_max_connections: The most this process may hold at once.
        statement_timeout_ms: How long one statement may run.
        lock_timeout_ms: How long one statement may wait for a lock.
    """
    return {
        "ENGINE": POSTGRES_ENGINE,
        "NAME": settings.postgres_db,
        "USER": settings.postgres_user,
        "PASSWORD": settings.postgres_password.get_secret_value(),
        "HOST": settings.postgres_host,
        "PORT": settings.postgres_port,
        # Required to be 0 beside a pool: the pool is what keeps connections alive.
        "CONN_MAX_AGE": 0,
        # With a pool this is its `check` on checkout: a connection the server closed is
        # replaced instead of handed out.
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "pool": {
                "min_size": 1,
                "max_size": pool_max_connections,
                "timeout": DEFAULT_POOL_TIMEOUT_SECONDS,
            },
            "options": session_options(
                statement_timeout_ms=statement_timeout_ms, lock_timeout_ms=lock_timeout_ms
            ),
            # Values bound by the server, as the SQLAlchemy stack's are, not spliced into the
            # statement by the client — Django's default with psycopg 3. Spliced, an uploaded
            # file or a chunk's text becomes part of the statement's text: what Postgres
            # shows of a session to others, and writes whole to its log when the statement
            # fails.
            "server_side_binding": True,
        },
    }


def superuser_database(settings: SuperuserSettings) -> dict[str, Any]:
    """The migration run's connection: the bootstrap superuser, unpooled, untimed.

    No pool — one connection for the life of a short process. No timeouts — DDL that
    legitimately runs long must not be cut off. Values spliced into statements by the
    client, Django's default: DDL takes no bound parameters, and Django's schema editor
    passes some.
    """
    return {
        "ENGINE": POSTGRES_ENGINE,
        "NAME": settings.postgres_db,
        "USER": settings.postgres_superuser,
        "PASSWORD": settings.postgres_superuser_password.get_secret_value(),
        "HOST": settings.postgres_host,
        "PORT": settings.postgres_port,
        "OPTIONS": {"options": session_options(statement_timeout_ms=None, lock_timeout_ms=None)},
    }


def close_pool(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Close the connection pool, for a process that is done with its database.

    The pool outlives every request: it belongs to the process, and its worker threads
    keep its connections alive in the background. A process that goes on living after the
    database has gone — a test run tearing its container down — closes it first, or those
    threads spend the rest of the run failing to reconnect.
    """
    connection = connections[alias]
    # Only the Postgres backend has a pool, and only when one is configured; the base
    # wrapper, which is all the type says this is, has no such method.
    close = getattr(connection, "close_pool", None)
    if close is not None:
        close()


def ping_database(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Run one trivial query, for a health route to learn whether storage answers.

    Raises whatever the attempt raised, untranslated: a health route reports any failure
    the same way, and has no use for the storage contract's distinctions.
    """
    connection = connections[alias]
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    finally:
        # Back to the pool: a health probe must not be what holds a connection.
        connection.close()
