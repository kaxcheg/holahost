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

import re
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import TextClause, create_engine, text
from tests._support.catalog import catalog_snapshot
from tests._support.migrate import manage_process, migrate_process, run_migrate

from domain.value_objects.document_status import DocumentStatus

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
        have built, stated once: every table, the cascading foreign keys Django cannot
        declare, and isolation switched on — on every table, with no exemption."""
        snapshot = catalog_snapshot(django_built)

        assert {row[0] for row in snapshot["columns"]} == {
            "documents",
            "chunks",
            "document_sources",
        }
        for table in ("chunks", "document_sources"):
            assert (
                table,
                f"{table}_document_id_fkey",
                "f",
                "FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE",
            ) in snapshot["constraints"]
        assert snapshot["row_level_security"] == [
            ("chunks", True, True),
            ("document_sources", True, True),
            ("documents", True, True),
        ]
        assert [(row[0], row[1]) for row in snapshot["policies"]] == [
            ("chunks", "owner_isolation"),
            ("document_sources", "owner_isolation"),
            ("documents", "owner_isolation"),
        ]
        assert "vector" in [row[0] for row in snapshot["extensions"]]

    def test_a_row_written_without_the_upload_s_state_reads_as_indexed_once(
        self, django_built: str
    ) -> None:
        """What the previous release's `INSERT` leaves behind while a rollout is under way —
        the migration is applied before the new containers start. Identical for both tools
        by the catalog comparison above; stated once, here, because the values matter."""
        defaults = {
            row[2]: row[5]
            for row in catalog_snapshot(django_built)["columns"]
            if row[0] == "documents" and row[5] is not None
        }

        assert defaults == {"status": "'indexed'::text", "version": "1", "attempts": "0"}

    def test_a_row_may_hold_every_status_the_domain_has_and_no_other(
        self, django_built: str
    ) -> None:
        """The one link between `DocumentStatus` and the database. The migrations spell the
        statuses out — each records the schema as of its own release — so a status added
        to the enum without a migration is found here rather than by the first row to hold
        it. Identical for both tools by the catalog comparison above."""
        (definition,) = (
            row[3]
            for row in catalog_snapshot(django_built)["constraints"]
            if row[:2] == ("documents", "documents_status_known")
        )

        allowed = re.findall(r"'([^']*)'::text", definition)

        assert sorted(allowed) == sorted(status.value for status in DocumentStatus)


# The migration that adds the upload's state and the stored files, and the one before it,
# as each tool's own command line names them.
_UPLOAD_STATE: dict[str, dict[str, tuple[str, ...]]] = {
    "alembic": {
        "before": ("upgrade", "20260809_1200"),
        "apply": ("upgrade", "20261214_1200"),
        "revert": ("downgrade", "20260809_1200"),
    },
    "django": {
        "before": ("migrate", "rag_documents", "0001"),
        "apply": ("migrate", "rag_documents", "0002"),
        "revert": ("migrate", "rag_documents", "0001"),
    },
}

# An `INSERT` as the release before this migration writes it: it names none of the columns
# the migration adds.
_INSERT_AS_THE_PREVIOUS_RELEASE = text(
    "INSERT INTO documents"
    " (id, owner_subject, name, mime_type, chunk_count, created_at, updated_at)"
    " VALUES (gen_random_uuid(), 'user-1', :name, 'application/pdf', 3, now(), now())"
)


def _manage(tool: str, *arguments: str, dsn: str) -> None:
    result = manage_process(tool, *arguments, superuser_dsn=dsn)
    assert result.returncode == 0, result.stdout + result.stderr


def _execute(dsn: str, statement: TextClause, **parameters: object) -> list[tuple[object, ...]]:
    """One statement as the superuser, committed; its rows, if it returns any."""
    engine = create_engine(dsn)
    try:
        with engine.begin() as connection:
            result = connection.execute(statement, parameters)
            return [tuple(row) for row in result] if result.returns_rows else []
    finally:
        engine.dispose()


@pytest.mark.parametrize("tool", ["alembic", "django"])
class TestTheUploadStateIsAddedToADatabaseInUse:
    """Every other database in this suite is migrated while empty. This one holds a
    document when the migration arrives, and takes another from the previous release
    afterwards — a rollout migrates first and swaps the containers second."""

    def test_documents_stored_before_and_during_the_rollout_read_as_indexed_once(
        self, superuser_dsn: str, tool: str
    ) -> None:
        dsn = _create_database(superuser_dsn, f"in_use_under_{tool}")
        _manage(tool, *_UPLOAD_STATE[tool]["before"], dsn=dsn)
        _execute(dsn, _INSERT_AS_THE_PREVIOUS_RELEASE, name="Stored before the migration")

        _manage(tool, *_UPLOAD_STATE[tool]["apply"], dsn=dsn)
        _execute(dsn, _INSERT_AS_THE_PREVIOUS_RELEASE, name="Stored by the previous release")

        rows = _execute(
            dsn,
            text(
                "SELECT name, status, version, attempts, failure_code, failure_details"
                " FROM documents ORDER BY created_at"
            ),
        )
        assert rows == [
            ("Stored before the migration", "indexed", 1, 0, None, None),
            ("Stored by the previous release", "indexed", 1, 0, None, None),
        ]

    def test_reverting_it_leaves_the_schema_as_it_was(self, superuser_dsn: str, tool: str) -> None:
        dsn = _create_database(superuser_dsn, f"reverted_under_{tool}")
        _manage(tool, *_UPLOAD_STATE[tool]["before"], dsn=dsn)
        _execute(dsn, _INSERT_AS_THE_PREVIOUS_RELEASE, name="Stored before the migration")
        before = catalog_snapshot(dsn)
        _manage(tool, *_UPLOAD_STATE[tool]["apply"], dsn=dsn)

        _manage(tool, *_UPLOAD_STATE[tool]["revert"], dsn=dsn)

        assert catalog_snapshot(dsn) == before
        assert _execute(dsn, text("SELECT name, chunk_count FROM documents")) == [
            ("Stored before the migration", 3)
        ]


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
