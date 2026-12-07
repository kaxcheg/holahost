"""The Django stack's application factory — where the pieces get assembled into one ASGI app.

`scripts/bootstrap_django.py` calls both functions once settings, secrets and logging are
ready: Django is set up first, the application built on it second. Its peer is
`interface/fastapi/app.py`, which assembles the same service from the same values.

Neither the settings nor the stack are assembled here. `holahost_django` decides what a
serving process's Django settings are and puts the platform's edge in front of the
application, because these are platform rules whose violations are silent. What is left
below is this service's own values, and they come from `interface/http/`, which both stacks
read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from holahost_auth import HolahostAuthMiddleware
from holahost_django import app_database, create_edge_app, service_settings, setup_django
from holahost_http import ASGIApp, Middleware

from config.settings import Settings
from infrastructure.db.django.apps import DJANGO_APP
from interface.http.api_base import API_BASE_URL
from interface.http.edge import (
    HEALTH_PATH,
    MAX_REQUEST_BODY_SIZE,
    MISSING_REQUEST_ID_ERROR,
    bucket_for,
)
from interface.http.errors import ERROR_CONTRACT, SILENT_500_TYPES
from interface.http.singletons import get_auth_config, get_rate_limiter

URLCONF = "interface.django.urls"


def django_settings(database: Mapping[str, Any]) -> dict[str, Any]:
    """Django's settings for serving this service: its app, routes and error contract,
    over `database`. Everything but the connection is fixed for the service, which is why
    the connection is the one argument."""
    return service_settings(
        installed_apps=[DJANGO_APP],
        database=database,
        api_base_url=API_BASE_URL,
        urlconf=URLCONF,
        error_contract=ERROR_CONTRACT,
        silent_500_types=SILENT_500_TYPES,
    )


def configure_django(settings: Settings) -> None:
    """Set Django up for serving, on the application's own — unprivileged — database
    identity.

    Before anything imports a model: the ORM's classes register themselves with the app
    registry this call creates.
    """
    setup_django(django_settings(app_database(settings)))


def create_app() -> ASGIApp:
    return create_edge_app(
        # Built here rather than by the factory because the auth library depends on
        # `holahost-http` and not the other way round. Its `public_paths` is the one
        # declaration of what needs no token — the factory reads it back to exempt the same
        # paths from the `X-Request-ID` requirement, and fills in the platform's rejection
        # logger, so all four middleware report a refusal the same way.
        authentication=Middleware(
            HolahostAuthMiddleware,
            config=get_auth_config(),
            public_paths=(HEALTH_PATH,),
        ),
        rate_limiter=get_rate_limiter(),
        bucket_for=bucket_for,
        max_request_body_size=MAX_REQUEST_BODY_SIZE,
        # A service that also checks something *inside* the body derives the transport cap
        # from that limit with `body_cap_for_upload` and advertises the inner one here, so
        # a caller told to trim is not refused a second time with a different number.
        missing_request_id_error=MISSING_REQUEST_ID_ERROR,
    )
