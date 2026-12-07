"""A database's schema, read back out of the Postgres catalog for comparison.

The service has two descriptions of one schema — `infrastructure/db/sqlalchemy/schema.py`
with its Alembic revisions, and the Django models with their migrations — and a database is
built by one of them, whichever stack its environment runs. "The same schema" is therefore a claim
that needs a definition, and this is it: everything below, read from the catalog of a
database each tool built on its own, compares equal.

What is read is what a query can depend on: every column (name, position, type,
nullability, default), every constraint as Postgres itself spells it, every index, the
row-level-security switches and policies, and the installed extensions. What is left out
is each tool's own bookkeeping table, which the other has no reason to match.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine, text

BOOKKEEPING_TABLES = ("alembic_version", "django_migrations")

_QUERIES = {
    "columns": """
        SELECT c.relname, a.attnum, a.attname,
               format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid)
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = 'public' AND c.relkind = 'r'
          AND a.attnum > 0 AND NOT a.attisdropped
          AND c.relname <> ALL(:bookkeeping)
        ORDER BY c.relname, a.attnum
    """,
    "constraints": """
        SELECT c.relname, con.conname, con.contype::text, pg_get_constraintdef(con.oid)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname <> ALL(:bookkeeping)
        ORDER BY c.relname, con.conname
    """,
    "indexes": """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> ALL(:bookkeeping)
        ORDER BY tablename, indexname
    """,
    "row_level_security": """
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> ALL(:bookkeeping)
        ORDER BY c.relname
    """,
    "policies": """
        SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check
        FROM pg_policies
        WHERE schemaname = 'public'
        ORDER BY tablename, policyname
    """,
    "extensions": "SELECT extname FROM pg_extension ORDER BY extname",
}


def catalog_snapshot(dsn: str) -> dict[str, list[tuple[Any, ...]]]:
    """Everything the two stacks' schemas are compared by, keyed by kind."""
    engine = create_engine(dsn)
    try:
        with engine.connect() as connection:
            snapshot: dict[str, list[tuple[Any, ...]]] = {}
            for kind, query in _QUERIES.items():
                params = (
                    {"bookkeeping": list(BOOKKEEPING_TABLES)} if ":bookkeeping" in query else {}
                )
                snapshot[kind] = [tuple(row) for row in connection.execute(text(query), params)]
            return snapshot
    finally:
        engine.dispose()
