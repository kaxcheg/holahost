"""Django's commands for this service — `python -m scripts.django_manage <command>`.

The service's `manage.py`: `makemigrations` after a model changed, `sqlmigrate` to read
what a migration will run, `showmigrations` to see where a database stands — and `migrate`
itself, which is what `scripts.migrate` runs in an image built for the Django stack. Its
peer is `scripts/alembic_manage.py`.

Django has no settings module to find here; this sets it up in code, with the ORM alone and
this service's one app (`infrastructure/db/django/`, its migrations inside it), so a command
runs from anywhere.

Connects as the superuser: every command here either writes the schema or reads its
bookkeeping, and neither is something the application's own role may do. Needs the
superuser variables in the environment (`POSTGRES_DB`, `POSTGRES_SUPERUSER_PASSWORD`, and
`POSTGRES_HOST`/`POSTGRES_PORT` where the defaults do not fit) even for a command that
never connects, since they are what the connection is built from.
"""

from __future__ import annotations

import sys

from django.core.management import execute_from_command_line
from holahost_db import SuperuserSettings
from holahost_django import setup_django, storage_settings, superuser_database

from infrastructure.db.django.apps import DJANGO_APP


def main(arguments: list[str]) -> None:
    """Run one Django command: `arguments` are what follows `manage.py` on a command line."""
    setup_django(
        storage_settings(
            installed_apps=[DJANGO_APP], database=superuser_database(SuperuserSettings())
        )
    )
    execute_from_command_line(["django_manage", *arguments])


if __name__ == "__main__":
    main(sys.argv[1:])
