"""The FastAPI stack's migrations: Alembic's configuration, its `env.py` and the revisions.
Their peer is `django/migrations/`, next door.

A package, though Alembic loads these files by path and needs none: it is what puts them
in front of the import contracts, like the Django migrations.
"""

from pathlib import Path

ALEMBIC_INI = Path(__file__).with_name("alembic.ini")
"""Alembic's configuration, beside this file. Found by the file's own location, so no
command depends on the directory it is started from. Django needs no such pointer: it looks
for an app's migrations in the app."""
