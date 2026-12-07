"""Create (or re-assert) the unprivileged role the application connects as.

Run once per deploy, as the bootstrap superuser, *after* the migrations and *before* the
container swap — the same step under either web stack, which is why it speaks to Postgres
through the driver alone. Idempotent by construction: a fresh database gets the role
created, an existing one gets ``ALTER ROLE ... PASSWORD`` re-applied — which is the step
that makes a Secrets Manager rotation take effect, since nothing else in the stack changes
that password. That is why a restart alone never completes a rotation: it changes only what
the client *offers*.
"""

from __future__ import annotations

import psycopg
from psycopg import sql


def provision_app_role(*, superuser_dsn: str, app_user: str, app_password: str) -> None:
    """Create ``app_user`` if absent, then re-assert its attributes, password and grants.

    ``NOSUPERUSER`` and ``NOBYPASSRLS`` are spelled out rather than left to the
    ``CREATE ROLE`` default: for a service whose isolation rests on row-level security they
    are the entire point, and stating them re-asserts them on every deploy even if someone
    granted either attribute by hand meanwhile.

    The grants are DML only — no DDL, and notably no ownership: an owner could
    ``ALTER TABLE ... NO FORCE ROW LEVEL SECURITY`` or drop a policy outright.
    ``ON ALL TABLES`` re-runs after every migration run, so a table added by a future
    migration is covered by the deploy that creates it.

    Args:
        superuser_dsn: The elevated connection — ``SuperuserSettings().database_url``.
        app_user: The application role's name.
        app_password: Its password.
    """
    role = sql.Identifier(app_user)

    # psycopg's `sql` composition, not bind parameters. Postgres takes none in utility
    # statements (`ALTER ROLE ... PASSWORD %s` is a syntax error), so the password is
    # composed into the statement text — and `sql.Literal` escapes it for the server, never
    # for a paramstyle: a password of `a%b` stays `a%b`. An escaper that doubled the `%`
    # would store `a%%b` and fail every subsequent connection.
    #
    # One transaction, committed on leaving the block: either the role ends up with the
    # password and the grants, or nothing changed.
    with psycopg.connect(superuser_dsn) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (app_user,))
        if cursor.fetchone() is None:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))

        cursor.execute(
            sql.SQL(
                "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOBYPASSRLS "
                "NOCREATEDB NOCREATEROLE PASSWORD {}"
            ).format(role, sql.Literal(app_password))
        )
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        cursor.execute(
            sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
            ).format(role)
        )
