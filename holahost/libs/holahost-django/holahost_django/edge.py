"""A serving process: Django's settings for it, and its ASGI application behind the edge.

The edge is the platform's four ASGI middleware, in the platform's order, built by
``holahost_http.edge_stack`` — the same function the FastAPI binding hands to FastAPI. They
are not Django middleware and not DRF authentication or throttling classes, and the reason
is how Django is served. Under ASGI its handler reads the **whole request body** off the
wire before it creates the request object, so anything written inside Django — a
middleware, an authentication class, a throttle — answers 401 or 429 only after an
unauthenticated or over-quota caller's upload has been received in full. Wrapped around the
application, the checks run while the body is still on the wire, which is the whole point
of having them.

What reaches Django is therefore already authenticated and already counted. Its side of
the contract — reading the validated caller back out of the ASGI scope, and mapping an
exception to the error envelope — is in ``auth.py`` and ``error_handlers.py``.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from django.conf import settings
from django.core.asgi import get_asgi_application
from django.urls import get_resolver
from holahost_http import (
    ASGIApp,
    ErrorAnswers,
    ErrorContract,
    Middleware,
    PlatformError,
    RateLimiter,
    Receive,
    Scope,
    Send,
    edge_stack,
    wrap_in_edge,
)

from holahost_django.conf import storage_settings

API_BASE_URL_SETTING = "HOLAHOST_API_BASE_URL"
SERVICE_URLCONF_SETTING = "HOLAHOST_SERVICE_URLCONF"
ERROR_CONTRACT_SETTING = "HOLAHOST_ERROR_CONTRACT"
SILENT_500_TYPES_SETTING = "HOLAHOST_SILENT_500_TYPES"


def service_settings(
    *,
    installed_apps: Sequence[str],
    database: Mapping[str, Any],
    api_base_url: str,
    urlconf: str,
    error_contract: ErrorContract,
    silent_500_types: Sequence[type[Exception]] = (),
) -> dict[str, Any]:
    """Settings for a serving process: ``storage_settings`` plus the platform's HTTP half.

    A service states what is its own — its apps, its routes, its error contract — and
    everything else is decided here. Each of these is a platform rule whose violation is
    silent, which is the reason the FastAPI binding's ``create_edge_app`` decides the same
    things for a FastAPI service; Django learns them from its settings, so they are given
    here rather than to this binding's ``create_edge_app``.

    Args:
        installed_apps: The service's own Django apps. ``rest_framework`` is added here.
        database: The connection, from ``app_database``.
        api_base_url: ``/api/<svc>``. Every route of ``urlconf`` is mounted under it, here
            and nowhere else, so one added later cannot end up outside it by omission.
        urlconf: Dotted path of the service's URL module; its paths are relative to the
            base path.
        error_contract: The errors this service publishes and the status each answers
            with — the same table its FastAPI stack passes to ``create_edge_app``.
        silent_500_types: Extra types answered ``500`` without a traceback in the log.

    Raises:
        RuntimeError: ``error_contract`` has no status for ``InvalidPayloadError``.
    """
    # Built once to be refused now rather than on the first refused request: a contract
    # without `InvalidPayloadError` is a wiring defect of the service.
    ErrorAnswers(error_contract)
    return {
        **storage_settings(
            installed_apps=[*installed_apps, "rest_framework"],
            database=database,
        ),
        "DEBUG": False,
        # Nothing this process signs outlives it: no sessions, no CSRF tokens, no signed
        # cookies — the caller is a platform JWT the edge has already validated. A key per
        # process is therefore enough, and one less secret to store and rotate.
        "SECRET_KEY": secrets.token_urlsafe(50),
        # The service is reached through the platform gateway by path, and nothing here
        # builds a URL from the Host header — so there is no host to pin.
        "ALLOWED_HOSTS": ["*"],
        # Empty on purpose. What Django's middleware would add — sessions, CSRF, the
        # security headers of a browser-facing site — has no subject here, and what the
        # platform requires before routing runs as ASGI middleware around the whole
        # application, where it can refuse a request before its body is read.
        "MIDDLEWARE": [],
        "ROOT_URLCONF": "holahost_django.urls",
        # One body cap, and it is the edge's: Django's own would be a second number for
        # the same thing, answered with a different error.
        "DATA_UPLOAD_MAX_MEMORY_SIZE": None,
        "REST_FRAMEWORK": {
            "DEFAULT_AUTHENTICATION_CLASSES": ["holahost_django.auth.EdgeTokenAuthentication"],
            "DEFAULT_PERMISSION_CLASSES": ["holahost_django.auth.EdgeAuthenticated"],
            "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
            "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
            "DEFAULT_CONTENT_NEGOTIATION_CLASS": "holahost_django.negotiation.JsonOnlyNegotiation",
            "EXCEPTION_HANDLER": "holahost_django.error_handlers.exception_handler",
            # No user model: `django.contrib.auth` is not installed, and the default
            # `AnonymousUser` would import it.
            "UNAUTHENTICATED_USER": None,
            "UNAUTHENTICATED_TOKEN": None,
        },
        API_BASE_URL_SETTING: api_base_url,
        SERVICE_URLCONF_SETTING: urlconf,
        ERROR_CONTRACT_SETTING: error_contract,
        SILENT_500_TYPES_SETTING: tuple(silent_500_types),
    }


class _LifespanAcknowledged:
    """Answers the ASGI lifespan protocol, which Django's handler refuses outright.

    The server opens every application with a ``lifespan`` scope. Django raises on any
    scope that is not HTTP, which a server tolerates with a warning on each start; here it
    is acknowledged instead. There is nothing to start or stop — the composition root has
    already built everything by the time the application object exists.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


def create_edge_app(
    *,
    authentication: Middleware,
    rate_limiter: RateLimiter,
    bucket_for: Callable[[str, str], str | None],
    max_request_body_size: int,
    missing_request_id_error: PlatformError,
    reported_body_limit: int | None = None,
    missing_request_id_status: int = 422,
) -> ASGIApp:
    """Build the ASGI application with the platform's edge already in place.

    The peer of ``holahost_fastapi.create_edge_app``, taking the same edge arguments with
    the same meaning. What that function also takes — the routes, the base path, the error
    contract — goes to ``service_settings`` here, because Django learns them from its
    settings, and ``setup_django`` must already have run.

    Raises:
        RuntimeError: Django is not set up yet.
        TypeError: ``authentication`` was not built with a ``public_paths`` keyword, or was
            built with an ``on_rejected``.
    """
    if not settings.configured:
        raise RuntimeError(
            "create_edge_app() needs Django set up first — call "
            "setup_django(service_settings(...)) in the composition root"
        )
    stack = edge_stack(
        authentication=authentication,
        rate_limiter=rate_limiter,
        bucket_for=bucket_for,
        max_request_body_size=max_request_body_size,
        missing_request_id_error=missing_request_id_error,
        reported_body_limit=reported_body_limit,
        missing_request_id_status=missing_request_id_status,
    )
    # Resolve the routes now. Django imports the URL configuration — and through it every
    # view, serializer and adapter of the service — only when the first request arrives;
    # asked for here, a broken import stops the process at start instead of answering 500
    # to whoever calls first, after the deploy's health check has already passed.
    _ = get_resolver().url_patterns
    # `cast`: Django types its handler's scope as a `dict` where the specification, and
    # this platform's types with it, say a mutable mapping; both describe one callable.
    django_app = cast(ASGIApp, get_asgi_application())
    return wrap_in_edge(_LifespanAcknowledged(django_app), stack)
