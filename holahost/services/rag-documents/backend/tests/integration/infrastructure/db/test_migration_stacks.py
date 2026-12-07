"""Two migration tools, one schema.

The service ships two web stacks and each migrates the schema with its own tool: Alembic
for FastAPI, Django's migrations for Django. A database is migrated by one of them for its
whole life, so two things have to hold, and nothing but a real database shows either:

* **it does not matter which** — each tool, alone, on an empty database, leaves the same
  catalog behind, so the two stacks keep the same promises over the same constraints,
  indexes and policies. This is also the one place a schema change written for one tool
  only is caught;
* **the other tool cannot take a database over by accident** — neither reads the other's
  record, so the migration step of the wrong stack fails on the first table it tries to
  create and leaves the schema as it was.

Every database here is built by running the migration step as the deploy runs it
(`scripts.migrate`): a process of its own, with the image's `WEB_STACK` in its environment.
"""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import create_engine, text
from tests._support.catalog import catalog_snapshot
from tests._support.migrate import migrate_process, run_migrate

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
        """Columns, constraints, indexes, row-level security, policies, extensions — each
        as Postgres itself reports it. Compared kind by kind so a failure names what
        differs instead of printing two whole schemas."""
        by_alembic = catalog_snapshot(alembic_built)
        by_django = catalog_snapshot(django_built)

        for kind, built_by_alembic in by_alembic.items():
            assert by_django[kind] == built_by_alembic, f"the two stacks' {kind} differ"

    def test_the_comparison_has_something_to_compare(self, django_built: str) -> None:
        """Two empty catalogs are equal too. What the Django migrations are expected to
        have built, stated once: both tables, the cascading foreign key Django cannot
        declare, and isolation switched on."""
        snapshot = catalog_snapshot(django_built)

        assert {row[0] for row in snapshot["columns"]} == {"documents", "chunks"}
        assert (
            "chunks",
            "chunks_document_id_fkey",
            "f",
            "FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE",
        ) in snapshot["constraints"]
        assert snapshot["row_level_security"] == [
            ("chunks", True, True),
            ("documents", True, True),
        ]
        assert [(row[0], row[1]) for row in snapshot["policies"]] == [
            ("chunks", "owner_isolation"),
            ("documents", "owner_isolation"),
        ]
        assert "vector" in [row[0] for row in snapshot["extensions"]]


class TestADatabaseIsMigratedByOneTool:
    """An image built for the other stack, deployed to an environment whose database
    already exists: its migration step stops, and the deploy with it."""

    @pytest.mark.parametrize(("built_by", "then"), [("fastapi", "django"), ("django", "fastapi")])
    def test_the_other_stack_s_step_fails_and_leaves_the_tables_as_they_were(
        self, superuser_dsn: str, built_by: str, then: str
    ) -> None:
        database = f"{built_by}_then_{then}"
        dsn = _create_database(superuser_dsn, database)
        run_migrate(web_stack=built_by, superuser_dsn=superuser_dsn, database=database)
        before = catalog_snapshot(dsn)

        result = migrate_process(web_stack=then, superuser_dsn=superuser_dsn, database=database)

        assert result.returncode != 0
        assert "already exists" in result.stderr
        assert catalog_snapshot(dsn) == before
