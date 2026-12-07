"""The serving process's engine, built from the platform's Postgres identity.

The identities are the platform's (``holahost_db.AppRoleSettings`` and
``SuperuserSettings``), declared once and read by both persistence stacks; what is here is
their projection into what SQLAlchemy wants — an engine with a pool, configured to the
numbers ``holahost_db.connection`` sets for every stack.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from holahost_db import (
    DEFAULT_LOCK_TIMEOUT_MS,
    DEFAULT_POOL_MAX_CONNECTIONS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    session_options,
)
from sqlalchemy import URL, Engine, create_engine, event, make_url, text
from sqlalchemy.pool import ConnectionPoolEntry

DRIVER = "postgresql+psycopg"
"""SQLAlchemy's name for Postgres reached through psycopg 3."""

DEFAULT_POOL_SIZE = 5
"""Connections kept open between requests; the pool may grow past it, up to the platform's
ceiling, under load."""


def sqlalchemy_url(dsn: str) -> URL:
    """The platform's Postgres DSN as SQLAlchemy takes it: the same URL, naming the driver.

    The DSN a settings model assembles belongs to neither persistence stack — it is the
    plain ``postgresql://`` form. SQLAlchemy reads a bare ``postgresql`` as psycopg 2, so
    the driver is named here, in the one place that knows which is installed.
    """
    return make_url(dsn).set(drivername=DRIVER)


def build_engine(
    database_url: str,
    *,
    pool_size: int = DEFAULT_POOL_SIZE,
    pool_max_connections: int = DEFAULT_POOL_MAX_CONNECTIONS,
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
    on_connect: Callable[[Any], None] | None = None,
) -> Engine:
    """Build the process-shared ``Engine`` (and its connection pool) from a DSN.

    A composition root builds exactly one per process and hands it to a fresh
    ``SqlAlchemyUnitOfWork(engine)`` per request.

    The timeouts are the platform's, set on the session rather than left to the server
    default: without them a runaway query holds a pooled connection until the client gives
    up. Migrations are unaffected — they build their own engine, and DDL that legitimately
    runs longer must not be cut off.

    Args:
        database_url: ``AppRoleSettings().database_url``.
        pool_size: Connections kept open between requests.
        pool_max_connections: The most this process may hold at once.
        statement_timeout_ms: How long one statement may run.
        lock_timeout_ms: How long one statement may wait for a lock.
        on_connect: Run against every raw DBAPI connection the pool creates. This is where
            a per-connection type codec is registered (``pgvector``'s, for instance):
            registering it once on the engine is not enough, each new connection needs it.
    """
    engine = create_engine(
        sqlalchemy_url(database_url),
        pool_size=pool_size,
        max_overflow=max(pool_max_connections - pool_size, 0),
        pool_timeout=DEFAULT_POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        connect_args={
            "options": session_options(
                statement_timeout_ms=statement_timeout_ms, lock_timeout_ms=lock_timeout_ms
            )
        },
    )

    if on_connect is not None:
        hook = on_connect

        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_connection: Any, connection_record: ConnectionPoolEntry) -> None:
            hook(dbapi_connection)

    return engine


def ping_database(engine: Engine) -> None:
    """Run one trivial query, for a health route to learn whether storage answers.

    Raises whatever the attempt raised, untranslated: a health route reports any failure
    the same way, and has no use for the storage contract's distinctions.
    """
    # The connection goes back to the pool on leaving the block: a health probe must not
    # be what holds one.
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
