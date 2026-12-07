"""Django, set up for the tests that need it and no database.

The Django views are tested like the FastAPI routes: every port faked, nothing real behind
them. Django still has to be configured before a view can even be imported, and its
settings can be set once per process — so this configures it only if nothing has yet, with
the service's own settings (`interface.django.app.django_settings`) over a database that
does not exist. In a run that includes the integration suite, the real entry point has
already set Django up, against a real database, and this leaves it alone.

The FastAPI stack's counterpart is `tests/_support/fastapi.py`.
"""

from __future__ import annotations

from django.conf import settings
from django.core.asgi import get_asgi_application
from holahost_auth import TOKEN_SCOPE_KEY, TokenContext
from holahost_db import AppRoleSettings
from holahost_django import app_database, setup_django
from holahost_http import ASGIApp, Receive, RequestIdMiddleware, Scope, Send
from pydantic import SecretStr

from interface.django.app import django_settings


def ensure_django() -> None:
    if settings.configured:
        return
    nowhere = AppRoleSettings(
        postgres_db="unit",
        postgres_user="unit",
        postgres_password=SecretStr("not-a-real-password"),
        postgres_host="database.invalid",
    )
    setup_django(django_settings(app_database(nowhere)))


class _Caller:
    """Puts a caller in the ASGI scope, where `HolahostAuthMiddleware` puts the validated
    token — which is where a view and the completion event both read it."""

    def __init__(self, app: ASGIApp, token: TokenContext | None) -> None:
        self.app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._token is not None:
            scope.setdefault("state", {})[TOKEN_SCOPE_KEY] = self._token
        await self.app(scope, receive, send)


def build_views_app(token: TokenContext | None) -> ASGIApp:
    """Django's ASGI application with the routes and nothing of the edge but the request
    id, which a view's completion event reads.

    The middleware stack and its order are the edge's and are exercised end to end in
    `tests/integration/interface/http`; here the caller is injected, the way a FastAPI
    route's test overrides `current_token`.
    """
    ensure_django()
    django_app: ASGIApp = get_asgi_application()  # type: ignore[assignment]
    return RequestIdMiddleware(_Caller(django_app, token))
