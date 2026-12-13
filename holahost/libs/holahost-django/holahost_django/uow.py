"""The per-request transaction, on Django's connection."""

from __future__ import annotations

from types import TracebackType

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper

from holahost_django.translation import translate_db_errors


class DjangoUnitOfWork:
    """Owns one in-flight transaction on the calling thread's connection (the
    ``UnitOfWork`` port).

    The Django counterpart of ``SqlAlchemyUnitOfWork``, with the same shape seen from a use
    case: ``with uow:`` opens a transaction, a clean exit commits it, an exception rolls it
    back, and between two blocks no connection is held — which is what lets a use case do
    seconds of work (a parse, an embedding, a call to a vendor) without a pooled connection
    waiting on it.

    Where it differs is underneath. Django's connection is the calling thread's, reached
    through ``connections`` rather than held by this object, and the ORM runs every query
    on it implicitly. So nothing here hands a connection to an adapter, and an ORM adapter
    needs nothing from this object at all; ``connection()`` is the handle for the few
    statements the ORM has no word for (``set_config`` for row-level security).

    Autocommit is switched off for the block rather than the block wrapped in
    ``transaction.atomic()``: the port has ``commit()`` and ``rollback()`` a use case may
    call mid-block, and Django forbids both inside ``atomic``. The ORM's own ``atomic``
    blocks (a ``bulk_create``, a cascading ``delete``) nest inside this transaction and
    commit nothing by themselves.

    Re-entrant across sequential — not nested — ``with`` blocks in one request.
    """

    def __init__(self, alias: str = DEFAULT_DB_ALIAS) -> None:
        """Bind to a database alias. Cheap: no connection is taken until ``__enter__``."""
        self._alias = alias
        self._active = False

    def __enter__(self) -> DjangoUnitOfWork:
        if self._active:
            raise RuntimeError("uow.__enter__ called inside its own `with` block")
        # Active from here, which is what lets `connection()` answer; taken back if the
        # transaction does not open, since `__exit__` is not called for a block that never
        # began.
        self._active = True
        try:
            connection = self.connection()
            with translate_db_errors():
                # Checks a connection out of the pool; autocommit is on, as Django opens it.
                connection.ensure_connection()
                if not connection.get_autocommit():
                    # Another unit of work on this thread is mid-transaction on the same
                    # connection. Joining it would commit its work on this one's exit.
                    raise RuntimeError(
                        "the thread's connection is already inside a transaction — one unit "
                        "of work at a time per thread"
                    )
                connection.set_autocommit(False)
        except BaseException:
            self._active = False
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        # Refuses an exit without an enter: outside a block there is no transaction to end.
        connection = self.connection()
        try:
            with translate_db_errors():
                if exc_type is None:
                    connection.commit()
                else:
                    connection.rollback()
        finally:
            self._active = False
            # Back to the pool. The next `ensure_connection()` re-opens it with autocommit
            # on, so nothing of this block's state outlives it.
            with translate_db_errors():
                connection.close()

    def commit(self) -> None:
        with translate_db_errors():
            self.connection().commit()

    def rollback(self) -> None:
        with translate_db_errors():
            self.connection().rollback()

    def connection(self) -> BaseDatabaseWrapper:
        """The thread's connection, for a statement the ORM has no word for.

        An ORM adapter does not need it: its queries run on this connection by themselves,
        in whatever transaction is open on the thread. That one is open is the use case's
        to ensure — the block is where its atomicity and its row locks live — and no
        adapter calls this in order to check.

        Raises:
            RuntimeError: called outside a transaction — a wiring defect, since every port
                call is contracted to happen inside one.
        """
        if not self._active:
            raise RuntimeError("no active transaction")
        return connections[self._alias]
