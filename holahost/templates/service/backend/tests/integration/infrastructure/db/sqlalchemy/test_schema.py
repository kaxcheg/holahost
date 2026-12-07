"""The schema as the FastAPI stack holds it: Alembic's revisions build what
`sqlalchemy/schema.py` declares. Its peer is `django/test_schema.py`.

Holds from the first day, when there is neither a table nor a revision — and from the day a
table is declared in `sqlalchemy/schema.py`, fails until its revision is written.
"""

from __future__ import annotations

import pytest
from tests._support.migrate import manage_process

pytestmark = pytest.mark.integration


class TestTheMigrations:
    def test_they_build_what_the_tables_declare(self, superuser_dsn: str) -> None:
        # `alembic check` fails on any operation autogenerate would still render — a column,
        # an index or a type the revisions and `sqlalchemy/schema.py` disagree about.
        result = manage_process("alembic", "check", superuser_dsn=superuser_dsn)

        assert result.returncode == 0, result.stdout + result.stderr
