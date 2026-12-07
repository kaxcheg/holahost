"""Two migration tools, one schema.

The service ships two web stacks and each migrates the schema with its own tool: Alembic
for FastAPI, Django's migrations for Django. A database is migrated by one of them for its
whole life, so it must not matter which: each tool, alone, on an empty database, leaves the
same catalog behind, and the two stacks keep the same promises over the same constraints
and indexes. This is also the one place a schema change written for one tool only is
caught.

Every database here is built by running the migration step as the deploy runs it
(`scripts.migrate`): a process of its own, with the image's `WEB_STACK` in its environment.

While the service has no table the catalogs compared are empty, and what is exercised is
the step itself, on both stacks. The first table adds what makes the comparison bite — the
names it expects in the catalog — and the second property: that the step of the other
stack, run against a database that already has tables, fails and leaves them as they were.
`holahost/services/llm-client` has that full form.
"""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import create_engine, text
from tests._support.catalog import catalog_snapshot
from tests._support.migrate import run_migrate

pytestmark = pytest.mark.integration


def _dsn_for(superuser_dsn: str, database: str) -> str:
    parts = urlsplit(superuser_dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))


def _create_database(superuser_dsn: str, database: str) -> str:
    """An empty database on the suite's server, and the superuser's DSN for it."""
    # `CREATE DATABASE` cannot run inside a transaction block.
    engine = create_engine(superuser_dsn, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{database}"'))
    engine.dispose()
    return _dsn_for(superuser_dsn, database)


@pytest.fixture(scope="module")
def alembic_built(superuser_dsn: str) -> Iterator[str]:
    """A database only the FastAPI stack's migration step has touched."""
    database = "built_by_alembic"
    dsn = _create_database(superuser_dsn, database)
    run_migrate(web_stack="fastapi", superuser_dsn=superuser_dsn, database=database)
    yield dsn


@pytest.fixture(scope="module")
def django_built(superuser_dsn: str) -> Iterator[str]:
    """A database only the Django stack's migration step has touched."""
    database = "built_by_django"
    dsn = _create_database(superuser_dsn, database)
    run_migrate(web_stack="django", superuser_dsn=superuser_dsn, database=database)
    yield dsn


class TestTheTwoToolsBuildOneSchema:
    def test_the_catalogs_are_identical(self, alembic_built: str, django_built: str) -> None:
        """Columns, constraints, indexes — each as Postgres itself reports it. Compared
        kind by kind so a failure names what differs instead of printing two whole schemas."""
        by_alembic = catalog_snapshot(alembic_built)
        by_django = catalog_snapshot(django_built)

        for kind, built_by_alembic in by_alembic.items():
            assert by_django[kind] == built_by_alembic, f"the two stacks' {kind} differ"
