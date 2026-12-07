"""Django's settings, built in code from the values a service already validated.

No settings module, and so no ``DJANGO_SETTINGS_MODULE``: a module's body runs at import,
which would make Django read the environment a second time and on its own schedule —
before the composition root has fetched a password from Secrets Manager, or in a tool that
imports the module with no environment at all. A service has one validated ``Settings``
object; these functions project it, and ``setup_django`` hands the result to Django once.

Two levels, because two kinds of process set Django up. A migration run needs the ORM and
nothing else: ``storage_settings``, here. A serving process needs the HTTP half as well,
and that half is where the platform's rules live: ``edge.service_settings``, which builds
on this one.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

import django
from django.conf import settings as django_settings
from django.db import DEFAULT_DB_ALIAS


def storage_settings(
    *, installed_apps: Sequence[str], database: Mapping[str, Any]
) -> dict[str, Any]:
    """Settings for a process that only reaches the database — a migration run.

    Args:
        installed_apps: The service's Django apps: the packages holding its models, and —
            in each one's ``migrations`` subpackage, where Django looks unasked — its
            migrations.
        database: The connection, from ``superuser_database`` or ``app_database``.
    """
    return {
        "INSTALLED_APPS": list(installed_apps),
        "DATABASES": {DEFAULT_DB_ALIAS: dict(database)},
        "USE_TZ": True,
        "TIME_ZONE": "UTC",
        "DEFAULT_AUTO_FIELD": "django.db.models.BigAutoField",
        # The platform's logger is configured by the composition root; Django installing
        # its own would write a second, unstructured stream beside the JSON one.
        "LOGGING_CONFIG": None,
        "SILENCED_SYSTEM_CHECKS": [
            # W045 warns that a `RawSQL` check constraint is not validated by
            # `full_clean()`. Nothing here calls it — entities hold their invariants, the
            # database enforces them — and `RawSQL` is how a CHECK is written to read, in
            # the catalog, exactly like the one the service's Alembic revision creates.
            "models.W045",
            # E034 caps an index name at 30 characters, the limit of the shortest backend
            # Django supports. The platform runs on Postgres, whose limit is 63, and an
            # index has to carry the name the service's Alembic revision gave it — which a
            # naming convention spelling out table and columns takes past 30 at once.
            "models.E034",
        ],
    }


def setup_django(settings: Mapping[str, Any]) -> None:
    """Configure Django with ``settings`` and load its apps. Once per process.

    Raises:
        RuntimeError: Django is already configured. Its settings cannot be replaced, so a
            second call could only be silently ignored — and the caller would go on
            believing it runs on the settings it passed.
    """
    if django_settings.configured:
        raise RuntimeError(
            "Django is already configured — setup_django() is called once, by the "
            "composition root, before anything imports a model"
        )
    django_settings.configure(**settings)
    django.setup()
    # Django logs every 4xx it answers as a warning on this logger. Each of them already
    # has its `op_completed` event, so the warning is a second, unstructured line for the
    # same fact. Errors are left on: a traceback for an exception nobody mapped is the one
    # thing the completion event does not carry.
    logging.getLogger("django.request").setLevel(logging.ERROR)
