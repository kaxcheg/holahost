"""Row-level security on a SQLAlchemy connection: binding the subject, refusing to serve
without it.

The policies themselves are in each service's migration, and they are the same policies
whichever stack serves — the two share one schema. What a stack owns is only how it tells
Postgres who is asking; the setting, the question asked of the role and the refusal's words
are ``holahost_db.rls``'s.
"""

from __future__ import annotations

from holahost_db import DEFAULT_OWNER_SETTING, RLS_BYPASSED_MESSAGE, ROLE_BYPASSES_RLS_QUERY
from sqlalchemy import Connection, Engine, text

from holahost_sqlalchemy.translation import translate_db_errors


def bind_rls_owner(
    connection: Connection, owner: str, *, setting: str = DEFAULT_OWNER_SETTING
) -> None:
    """Scope the current transaction to ``owner``, for the policies to read.

    ``set_config(..., is_local=true)``, the parameterised equivalent of ``SET LOCAL``,
    which takes no bind parameter: neither half reaches statement text. Transaction-scoped,
    so it is reset by the commit or rollback that ends the block.

    Called once in **every** transaction, before its first statement on a subject's rows:
    what it scopes is the transaction, so the next one — a retry included — starts
    unscoped, and an unscoped transaction sees no rows and can write none.

    Args:
        connection: The open transaction's connection — ``SqlAlchemyUnitOfWork.connection()``.
        owner: The subject every row the transaction touches must belong to.
        setting: The session setting the policies read.
    """
    with translate_db_errors():
        connection.execute(
            text("SELECT set_config(:setting, :owner, true)"),
            {"setting": setting, "owner": owner},
        )


def assert_rls_is_enforced(engine: Engine) -> None:
    """Refuse to start on a connection that bypasses row-level security.

    Where isolation has exactly one enforcement point — the policies, with no adapter
    filtering by subject in its own SQL — a connecting role that is a superuser or carries
    ``BYPASSRLS`` silently serves and mutates every other subject's rows.

    Checked rather than trusted because that failure mode is invisible by construction: an
    integration suite proves isolation under a deliberately unprivileged role, so a
    deployment connecting as something else is covered by no passing test. One query at
    startup turns a total loss of isolation into a process that refuses to start.

    Raises:
        RuntimeError: the configured role can bypass RLS.
    """
    with engine.connect() as connection:
        row = connection.execute(text(ROLE_BYPASSES_RLS_QUERY)).first()
    # No row at all means the role is not in the catalog it just authenticated against —
    # not a state to serve traffic in either.
    if row is None or bool(row[0]):
        raise RuntimeError(RLS_BYPASSED_MESSAGE)
