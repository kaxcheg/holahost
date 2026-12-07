"""The per-request transaction, taken from the process-wide engine."""

from __future__ import annotations

from types import TracebackType

from sqlalchemy import Connection, Engine

from holahost_sqlalchemy.translation import translate_db_errors


class SqlAlchemyUnitOfWork:
    """Owns one in-flight transaction on a shared engine (the ``UnitOfWork`` port).

    Adapters are constructed with a reference to *this exact instance* and read
    ``.active_connection`` on every call: the application layer wraps every port call in
    ``with uow:``, so a connection is always active when an adapter method runs, and there
    is no standalone-connection fallback to keep working.

    Re-entrant across sequential — not nested — ``with`` blocks in one request, which is
    what a use case doing a cheap pre-check and then a locked write needs.
    """

    def __init__(self, engine: Engine) -> None:
        """Wrap an already-built ``Engine``.

        Cheap: no pool construction happens here, so this is safe to build fresh for every
        request under threadpool concurrency. Never call ``dispose()`` on an instance
        wrapping a *shared* engine — that disposes it for every other holder too; only the
        composition root that owns the engine should dispose it, at shutdown.
        """
        self._engine = engine
        self.active_connection: Connection | None = None

    def __enter__(self) -> SqlAlchemyUnitOfWork:
        with translate_db_errors():
            self.active_connection = self._engine.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.active_connection is None:
            raise RuntimeError("uow.__exit__ called without __enter__")
        conn = self.active_connection
        try:
            with translate_db_errors():
                if exc_type is None:
                    conn.commit()
                else:
                    conn.rollback()
        finally:
            conn.close()
            self.active_connection = None

    def commit(self) -> None:
        if self.active_connection is None:
            raise RuntimeError("commit() outside an active transaction")
        with translate_db_errors():
            self.active_connection.commit()

    def rollback(self) -> None:
        if self.active_connection is None:
            raise RuntimeError("rollback() outside an active transaction")
        with translate_db_errors():
            self.active_connection.rollback()

    def dispose(self) -> None:
        """Dispose the engine and its connection pool (test/process-shutdown lifecycle)."""
        self._engine.dispose()

    def connection(self) -> Connection:
        """The active connection, for an adapter running inside ``with uow:``.

        Raises:
            RuntimeError: called outside a transaction — a wiring defect, since every port
                call is contracted to happen inside one.
        """
        if self.active_connection is None:
            raise RuntimeError("no active transaction")
        return self.active_connection
