"""The suite's database refuses a write that its document's lock does not cover.

The invariant READ COMMITTED rests on (README, "READ COMMITTED is enough"): every change to
a document, its chunks and its files is made by a transaction holding that document's lock.
The fakes hold the use cases to it; this holds everything that reaches the database — each
adapter's SQL, on either stack, in a request or in the worker — and every integration test
that writes checks it along the way.

Installed on the suite's database only, never by a migration: the check reads the lock
table on every row written, and the deploy does not pay for what a test can prove.

A trigger on each of the three tables, after each row written: the session must hold the
advisory lock the adapters take (`infrastructure.db.document_lock`: the bound owner and the
identifier, hashed by `hashtextextended`), which
`pg_locks` shows with the key's high half in `classid`, its low half in `objid`, and
`objsubid = 1`. A refusal is a `check_violation`, so the adapters report it as the defect it
is (`IntegrityError`), not as a database to wait out. A superuser's session is let through:
it is a test arranging rows, not the application writing them.
"""

from __future__ import annotations

from holahost_db import DEFAULT_OWNER_SETTING
from sqlalchemy import create_engine

# The table, and the column that names the document a row belongs to.
_TABLES = {"documents": "id", "chunks": "document_id", "document_sources": "document_id"}

_FUNCTION = """
CREATE FUNCTION test_written_under_lock_{column}() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    held_for uuid;
    key bigint;
BEGIN
    IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN NULL;
    END IF;
    IF TG_OP = 'DELETE' THEN
        held_for := OLD.{column};
    ELSE
        held_for := NEW.{column};
    END IF;
    key := hashtextextended(
        coalesce(current_setting('{setting}', true), '') || ' ' || held_for::text, 0
    );
    IF NOT EXISTS (
        SELECT 1 FROM pg_locks
        WHERE locktype = 'advisory'
          AND pid = pg_backend_pid()
          AND granted
          AND objsubid = 1
          AND classid = ((key >> 32) & 4294967295)::oid
          AND objid = (key & 4294967295)::oid
    ) THEN
        RAISE EXCEPTION 'a % row of document % written without the document''s lock',
            TG_TABLE_NAME, held_for
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$
"""

_TRIGGER = """
CREATE TRIGGER test_written_under_lock
AFTER INSERT OR UPDATE OR DELETE ON {table}
FOR EACH ROW EXECUTE FUNCTION test_written_under_lock_{column}()
"""


def install(superuser_dsn: str) -> None:
    """Put the check on the suite's database, after its migrations.

    Through the driver's own connection, with no parameters: the function's body holds a
    `%`, which a parameterised execute would read as a placeholder.
    """
    engine = create_engine(superuser_dsn)
    connection = engine.raw_connection()
    try:
        cursor = connection.cursor()
        for column in sorted(set(_TABLES.values())):
            cursor.execute(_FUNCTION.format(column=column, setting=DEFAULT_OWNER_SETTING))
        for table, column in _TABLES.items():
            cursor.execute(_TRIGGER.format(table=table, column=column))
        connection.commit()
    finally:
        connection.close()
        engine.dispose()
