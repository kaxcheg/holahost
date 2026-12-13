"""Row-level security on Django's connection: binding the subject, refusing to serve without it.

The policies themselves are in each service's migration, and they are the same policies
whichever stack serves — the two share one schema. What a stack owns is only how it tells
Postgres who is asking; the setting, the question asked of the role and the refusal's words
are ``holahost_db.rls``'s.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper
from holahost_db import DEFAULT_OWNER_SETTING, RLS_BYPASSED_MESSAGE, ROLE_BYPASSES_RLS_QUERY

from holahost_django.translation import translate_db_errors


def bind_rls_owner(
    connection: BaseDatabaseWrapper, owner: str, *, setting: str = DEFAULT_OWNER_SETTING
) -> None:
    """Scope the current transaction to ``owner``, for the policies to read.

    ``set_config(..., is_local=true)``, the parameterised equivalent of ``SET LOCAL``,
    which takes no bind parameter: the caller-derived half never reaches statement text.
    Transaction-scoped, so it is reset by the commit or rollback that ends the block.

    Called once in **every** transaction, before its first statement on a subject's rows:
    what it scopes is the transaction, so the next one — a retry included — starts
    unscoped, and an unscoped transaction sees no rows and can write none.

    Args:
        connection: The open transaction's connection — ``DjangoUnitOfWork.connection()``.
        owner: The subject every row the transaction touches must belong to.
        setting: The session setting the policies read.
    """
    with translate_db_errors(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config(%s, %s, true)", [setting, owner])


def _call_off_the_event_loop[T](fn: Callable[[], T]) -> T:
    """Call ``fn`` where Django allows the database to be used.

    Django refuses its connections to a thread that has an event loop running: a blocking
    query there would stall every request the loop is serving. A composition root is such a
    thread without having asked to be — the ASGI server imports the application, and so
    runs everything the application's module does at import, from inside its loop. So a
    startup check that needs one query runs it on a thread of its own and waits for it;
    with no loop running, as in a test or a script, it simply runs.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn()
    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(fn).result()


def _role_bypasses_rls(alias: str) -> bool:
    connection = connections[alias]
    try:
        with connection.cursor() as cursor:
            cursor.execute(ROLE_BYPASSES_RLS_QUERY)
            row = cursor.fetchone()
    finally:
        connection.close()
    # No row at all means the role is not in the catalog it just authenticated against —
    # not a state to serve traffic in either.
    return row is None or bool(row[0])


def assert_rls_is_enforced(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Refuse to start on a connection that bypasses row-level security.

    The same check, on the same condition, as ``holahost_sqlalchemy.assert_rls_is_enforced``:
    where isolation has exactly one enforcement point — the policies, with no adapter
    filtering by subject in its own queries — a role that is a superuser or carries
    ``BYPASSRLS`` silently serves and mutates every other subject's rows, and no passing
    test says so.

    Raises:
        RuntimeError: the configured role can bypass RLS.
    """
    if _call_off_the_event_loop(lambda: _role_bypasses_rls(alias)):
        raise RuntimeError(RLS_BYPASSED_MESSAGE)
