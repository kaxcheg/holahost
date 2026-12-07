"""`current_token` — a FastAPI route's handle on the caller the edge validated.

The validation itself is `holahost_auth`'s and is tested there, with no framework behind
the middleware. What is asserted here is the binding: the dependency hands a route exactly
what the middleware stored, and never stands in for it.
"""

from __future__ import annotations

from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from holahost_auth import TOKEN_SCOPE_KEY, TokenContext
from holahost_http import ASGIApp, Receive, Scope, Send
from starlette.middleware import Middleware

from holahost_fastapi import current_token

CALLER = TokenContext(subject="user-1", client_id="guest-reply-cli", roles=(), act=None)


class StubAuthMiddleware:
    """Stands in for `HolahostAuthMiddleware` — writes the same scope key, validates nothing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope.setdefault("state", {})[TOKEN_SCOPE_KEY] = CALLER
        await self.app(scope, receive, send)


def _app(*, authenticated: bool) -> FastAPI:
    app = FastAPI(middleware=[Middleware(StubAuthMiddleware)] if authenticated else [])

    @app.get("/protected")
    def protected(caller: Annotated[TokenContext, Depends(current_token)]) -> dict[str, str]:
        return {"subject": caller.subject, "client_id": caller.client_id}

    return app


def test_the_route_gets_the_caller_the_edge_stored() -> None:
    """The route declares no `Authorization` parameter and nothing re-reads the header, so
    the caller reaching the handler can only be the one the middleware stored."""
    response = TestClient(_app(authenticated=True)).get("/protected")

    assert response.status_code == 200
    assert response.json() == {"subject": "user-1", "client_id": "guest-reply-cli"}


def test_a_route_the_edge_did_not_authenticate_is_a_wiring_error_not_a_401() -> None:
    """An unauthenticated route reported as 401 would blame the caller for a defect."""
    with pytest.raises(RuntimeError, match="HolahostAuthMiddleware") as refused:
        TestClient(_app(authenticated=False)).get("/protected")

    assert "GET /protected" in str(refused.value)
