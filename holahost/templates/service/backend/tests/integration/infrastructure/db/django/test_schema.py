"""The schema as the Django stack holds it: Django's migrations build what
`django/models.py` declares. Its peer is `sqlalchemy/test_schema.py`.

Holds from the first day, when there is neither a model nor a migration — and from the day
a model is declared in `django/models.py`, fails until its migration is written.
"""

from __future__ import annotations

import pytest
from tests._support.migrate import manage_process

pytestmark = pytest.mark.integration


class TestTheMigrations:
    def test_they_build_what_the_models_declare(self, superuser_dsn: str) -> None:
        # `makemigrations --check` fails while a migration is still to be written — a field,
        # an index or an option the migrations and `django/models.py` disagree about.
        result = manage_process(
            "django", "makemigrations", "--check", "--dry-run", superuser_dsn=superuser_dsn
        )

        assert result.returncode == 0, result.stdout + result.stderr
