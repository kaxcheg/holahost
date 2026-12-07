"""Alembic's commands for this service — `python -m scripts.alembic_manage <command>`.

The service's `alembic`: `revision --autogenerate` after a table changed, `upgrade head
--sql` to read what a revision will run, `current` and `history` to see where a database
stands — and `upgrade head` itself, which is what `scripts.migrate` runs in an image built
for the FastAPI stack. Its peer is `scripts/django_manage.py`.

Alembic looks for its configuration in the directory it is started from; this service's is
with the revisions it configures (`infrastructure/db/sqlalchemy/migrations/`), and this
passes its location, so a command runs from anywhere.

Connects as the superuser: a command that reaches the database either writes the schema or
reads its bookkeeping, and neither is something the application's own role may do. Such a
command needs the superuser variables in the environment (`POSTGRES_DB`,
`POSTGRES_SUPERUSER_PASSWORD`, and `POSTGRES_HOST`/`POSTGRES_PORT` where the defaults do not
fit); one that only reads the revision files — `history`, `heads` — needs none.
"""

from __future__ import annotations

import sys

from alembic.config import CommandLine

from infrastructure.db.sqlalchemy.migrations import ALEMBIC_INI


def main(arguments: list[str]) -> None:
    """Run one Alembic command: `arguments` are what follows `alembic` on a command line."""
    CommandLine(prog="alembic_manage").main(["--config", str(ALEMBIC_INI), *arguments])


if __name__ == "__main__":
    main(sys.argv[1:])
