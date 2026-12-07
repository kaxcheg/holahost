"""The engine a serving process gets — configured to the platform's numbers, not SQLAlchemy's.

No live database: an engine is built lazily, so what it would connect with can be read off
it. That it really serves a transaction is every service's integration suite.
"""

from __future__ import annotations

from typing import Any

import pytest
from holahost_db import (
    DEFAULT_POOL_MAX_CONNECTIONS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    session_options,
)
from sqlalchemy import Engine
from sqlalchemy.pool import QueuePool

from holahost_sqlalchemy import DEFAULT_POOL_SIZE, build_engine, sqlalchemy_url

DSN = "postgresql://app:p%40ss@postgres:5432/ragdocs"


def _pool(engine: Engine) -> QueuePool:
    pool = engine.pool
    assert isinstance(pool, QueuePool)
    return pool


class TestTheUrl:
    def test_the_platform_s_dsn_is_given_this_stack_s_driver(self) -> None:
        # A bare `postgresql` is psycopg 2 to SQLAlchemy, which is not installed.
        assert sqlalchemy_url(DSN).drivername == "postgresql+psycopg"

    def test_nothing_else_about_it_changes(self) -> None:
        url = sqlalchemy_url(DSN)

        assert (url.username, url.password, url.host, url.port, url.database) == (
            "app",
            "p@ss",
            "postgres",
            5432,
            "ragdocs",
        )


class TestTheEngine:
    def test_the_pool_holds_no_more_than_the_platform_allows(self) -> None:
        pool = _pool(build_engine(DSN))

        # Kept open between requests, plus what it may grow by under load: the same
        # ceiling the Django stack's pool is given.
        assert pool.size() == DEFAULT_POOL_SIZE
        assert pool.size() + pool._max_overflow == DEFAULT_POOL_MAX_CONNECTIONS

    def test_a_request_waits_for_a_connection_as_long_as_under_either_stack(self) -> None:
        assert _pool(build_engine(DSN))._timeout == DEFAULT_POOL_TIMEOUT_SECONDS

    def test_a_pool_as_large_as_the_ceiling_does_not_overflow(self) -> None:
        pool = _pool(build_engine(DSN, pool_size=DEFAULT_POOL_MAX_CONNECTIONS + 5))

        assert pool._max_overflow == 0

    def test_the_session_starts_with_the_platform_s_options(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, Any] = {}
        engine = build_engine(DSN, statement_timeout_ms=100, lock_timeout_ms=50)

        def connect(*args: Any, **kwargs: Any) -> None:
            captured.update(kwargs)
            raise RuntimeError("stop before the network")

        monkeypatch.setattr(engine.dialect, "connect", connect)
        with pytest.raises(RuntimeError, match="stop before the network"):
            engine.connect()

        assert captured["options"] == session_options(statement_timeout_ms=100, lock_timeout_ms=50)
