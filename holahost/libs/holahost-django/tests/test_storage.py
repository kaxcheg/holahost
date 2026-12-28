"""The storage half, as far as it can be tested with no database.

What needs a real Postgres — the transaction itself, the pool, row-level security, a
migration run — is exercised in each service's integration suite, where the schema is.
Here: the projections and the classification.
"""

from __future__ import annotations

import asyncio
import threading

import psycopg.errors
import pytest
from django.db import utils as django_errors
from holahost_db import (
    DEFAULT_POOL_MAX_CONNECTIONS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    AppRoleSettings,
    ConcurrentUpdateError,
    IntegrityError,
    StorageUnavailableError,
    SuperuserSettings,
    session_options,
)
from pydantic import SecretStr

from holahost_django import (
    DjangoUnitOfWork,
    app_database,
    setup_django,
    storage_settings,
    superuser_database,
    translate_db_errors,
)
from holahost_django.rls import _call_off_the_event_loop


class TestAStartupCheckUnderAnAsgiServer:
    """The server imports the application from inside its event loop, so the composition
    root — and the one query its row-level-security check needs — runs on a thread Django
    refuses its connections to."""

    def test_inside_a_running_loop_the_check_runs_on_another_thread(self) -> None:
        async def composition_root() -> int | None:
            return _call_off_the_event_loop(threading.get_ident)

        assert asyncio.run(composition_root()) != threading.get_ident()

    def test_with_no_loop_running_it_simply_runs(self) -> None:
        assert _call_off_the_event_loop(threading.get_ident) == threading.get_ident()

    def test_what_the_check_raises_reaches_the_caller(self) -> None:
        def refuse() -> None:
            raise RuntimeError("refusing to start")

        async def composition_root() -> None:
            _call_off_the_event_loop(refuse)

        with pytest.raises(RuntimeError, match="refusing to start"):
            asyncio.run(composition_root())


def _wrapped(django_type: type[Exception], cause: BaseException | None) -> Exception:
    """A database error as Django raises it: its own type, the driver's as the cause."""
    error = django_type("boom")
    error.__cause__ = cause
    return error


class TestTranslation:
    @pytest.mark.parametrize(
        "cause",
        [
            psycopg.errors.SerializationFailure(),
            psycopg.errors.DeadlockDetected(),
            psycopg.errors.QueryCanceled(),
        ],
        ids=["serialization failure", "deadlock", "lock-wait timeout"],
    )
    def test_a_rolled_back_transaction_is_retryable(self, cause: BaseException) -> None:
        with pytest.raises(ConcurrentUpdateError), translate_db_errors():
            raise _wrapped(django_errors.OperationalError, cause)

    @pytest.mark.parametrize(
        "cause",
        [
            psycopg.errors.UniqueViolation(),
            psycopg.errors.ForeignKeyViolation(),
            psycopg.errors.CheckViolation(),
            psycopg.errors.InsufficientPrivilege(),
        ],
        ids=["unique", "foreign key", "check", "rls with check"],
    )
    def test_a_violated_invariant_is_a_defect(self, cause: BaseException) -> None:
        with pytest.raises(IntegrityError), translate_db_errors():
            raise _wrapped(django_errors.IntegrityError, cause)

    def test_anything_else_from_the_driver_is_unavailable_storage(self) -> None:
        with pytest.raises(StorageUnavailableError), translate_db_errors():
            raise _wrapped(django_errors.OperationalError, psycopg.OperationalError())

    def test_an_error_django_raised_by_itself_is_unavailable_storage(self) -> None:
        # No driver error behind it: nothing more is known than that the call failed.
        with pytest.raises(StorageUnavailableError), translate_db_errors():
            raise _wrapped(django_errors.InterfaceError, None)

    def test_a_raw_driver_error_is_classified_too(self) -> None:
        with pytest.raises(ConcurrentUpdateError), translate_db_errors():
            raise psycopg.errors.DeadlockDetected()

    def test_the_driver_s_error_stays_in_the_chain(self) -> None:
        cause = psycopg.errors.DeadlockDetected()
        with pytest.raises(ConcurrentUpdateError) as caught, translate_db_errors():
            raise _wrapped(django_errors.OperationalError, cause)

        assert caught.value.__cause__ is not None
        assert caught.value.__cause__.__cause__ is cause

    def test_what_is_not_a_database_error_passes_through(self) -> None:
        with pytest.raises(KeyError), translate_db_errors():
            raise KeyError("not storage")


class TestTheTwoIdentities:
    _APP = AppRoleSettings(
        postgres_db="svc",
        postgres_user="svc_app",
        postgres_password=SecretStr("app-password"),
        postgres_host="db",
        postgres_port=6543,
    )
    _SUPERUSER = SuperuserSettings(
        postgres_db="svc",
        postgres_superuser="postgres",
        postgres_superuser_password=SecretStr("super-password"),
        postgres_host="db",
        postgres_port=6543,
    )

    def test_the_application_connects_as_the_unprivileged_role(self) -> None:
        database = app_database(self._APP)

        assert (database["USER"], database["PASSWORD"]) == ("svc_app", "app-password")
        assert (database["NAME"], database["HOST"], database["PORT"]) == ("svc", "db", 6543)

    def test_the_application_s_connection_is_pooled(self) -> None:
        database = app_database(self._APP, pool_max_connections=7)

        assert database["OPTIONS"]["pool"]["max_size"] == 7
        # Django refuses a pool beside persistent connections.
        assert database["CONN_MAX_AGE"] == 0

    def test_the_pool_holds_no_more_than_the_platform_allows(self) -> None:
        # The same ceiling, and the same wait for a connection, as the SQLAlchemy stack's
        # pool: switching a service's stack changes neither.
        pool = app_database(self._APP)["OPTIONS"]["pool"]

        assert pool["max_size"] == DEFAULT_POOL_MAX_CONNECTIONS
        assert pool["timeout"] == DEFAULT_POOL_TIMEOUT_SECONDS

    def test_the_application_s_connection_carries_the_platform_s_timeouts(self) -> None:
        options = app_database(self._APP, statement_timeout_ms=1234, lock_timeout_ms=567)[
            "OPTIONS"
        ]["options"]

        # The one string both stacks start a session with.
        assert options == session_options(statement_timeout_ms=1234, lock_timeout_ms=567)

    def test_the_application_s_values_travel_apart_from_its_statements(self) -> None:
        # Bound by the server, as the SQLAlchemy stack's are: an uploaded file or a chunk's
        # text never becomes part of a statement's text — the one Postgres logs whole when
        # the statement fails.
        assert app_database(self._APP)["OPTIONS"]["server_side_binding"] is True

    def test_a_migration_run_binds_its_values_into_its_statements(self) -> None:
        # DDL takes no bound parameters, and Django's schema editor passes some.
        assert "server_side_binding" not in superuser_database(self._SUPERUSER)["OPTIONS"]

    def test_a_migration_run_connects_as_the_superuser(self) -> None:
        database = superuser_database(self._SUPERUSER)

        assert (database["USER"], database["PASSWORD"]) == ("postgres", "super-password")

    def test_a_migration_run_is_neither_pooled_nor_timed(self) -> None:
        # DDL that legitimately runs long must not be cut off.
        options = superuser_database(self._SUPERUSER)["OPTIONS"]

        assert "pool" not in options
        assert "statement_timeout" not in options["options"]


class TestSettings:
    def test_storage_settings_carry_the_apps_and_the_one_database(self) -> None:
        settings = storage_settings(installed_apps=["svc.db.django"], database={"NAME": "svc"})

        assert settings["INSTALLED_APPS"] == ["svc.db.django"]
        assert settings["DATABASES"] == {"default": {"NAME": "svc"}}

    def test_an_app_s_migrations_are_where_django_looks_for_them(self) -> None:
        # In the app's own `migrations` package: no setting moves them somewhere a reader
        # of the app would not look.
        settings = storage_settings(installed_apps=["svc.db.django"], database={})

        assert "MIGRATION_MODULES" not in settings

    def test_django_does_not_install_logging_of_its_own(self) -> None:
        settings = storage_settings(installed_apps=[], database={})

        assert settings["LOGGING_CONFIG"] is None

    def test_django_is_set_up_once(self) -> None:
        # Already configured by this suite's conftest; a second call could only be ignored.
        with pytest.raises(RuntimeError, match="already configured"):
            setup_django(storage_settings(installed_apps=[], database={}))


class TestUnitOfWorkGuards:
    def test_a_connection_asked_for_outside_a_transaction_is_a_wiring_defect(self) -> None:
        with pytest.raises(RuntimeError, match="no active transaction"):
            DjangoUnitOfWork().connection()

    def test_an_exit_without_an_enter_is_refused(self) -> None:
        with pytest.raises(RuntimeError, match="no active transaction"):
            DjangoUnitOfWork().__exit__(None, None, None)
