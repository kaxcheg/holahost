"""Django is set up once for the whole run, the way a composition root does it.

Its settings cannot be replaced once configured, so every test shares one configuration:
the test application's routes, its error contract, and a database nothing ever connects
to — what is under test here is the binding, and the storage half is exercised against a
real Postgres in each service's integration suite.
"""

from __future__ import annotations

import pytest
from holahost_db import AppRoleSettings
from pydantic import SecretStr

from holahost_django import app_database, service_settings, setup_django
from tests.support import API_BASE_URL, CONTRACT, SILENT_500_TYPES


def pytest_configure(config: pytest.Config) -> None:
    database = app_database(
        AppRoleSettings(
            postgres_db="svc",
            postgres_user="svc_app",
            postgres_password=SecretStr("not-a-real-password"),
            postgres_host="database.invalid",
        )
    )
    setup_django(
        service_settings(
            installed_apps=[],
            database=database,
            api_base_url=API_BASE_URL,
            urlconf="tests.urls",
            error_contract=CONTRACT,
            silent_500_types=SILENT_500_TYPES,
        )
    )
