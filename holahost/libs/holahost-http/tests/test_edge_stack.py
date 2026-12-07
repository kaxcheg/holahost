"""The edge's four middleware, built and applied with nothing but ASGI in sight.

What the stack does behind each web stack's application is tested in that stack's library
(`holahost_fastapi`, `holahost_django`). What is asserted here is the half both rest on:
the list is in the platform's order, and `wrap_in_edge` puts it in front of any ASGI
callable in that same order.
"""

from __future__ import annotations

from typing import Any

import pytest

from holahost_http import (
    ASGIApp,
    BodySizeLimitMiddleware,
    MalformedRequestError,
    Middleware,
    RateLimitMiddleware,
    Receive,
    RequestIdMiddleware,
    Scope,
    Send,
    edge_stack,
    wrap_in_edge,
)
from holahost_http.observability import log_rejection
from holahost_http.testing import AsgiClient


class StubAuthMiddleware:
    """Stands in for `HolahostAuthMiddleware`: same constructor keywords, no JWKS."""

    def __init__(self, app: ASGIApp, /, *, public_paths: Any = (), **kwargs: Any) -> None:
        self.app = app
        self.public_paths = public_paths
        self.kwargs = kwargs

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


class _NoLimit:
    def check(self, *, client_id: str, subject: str, bucket: str, is_service: bool) -> None:
        return None


def _stack(authentication: Middleware | None = None) -> list[Middleware]:
    return edge_stack(
        authentication=authentication
        if authentication is not None
        else Middleware(StubAuthMiddleware, public_paths=("/health",)),
        rate_limiter=_NoLimit(),
        bucket_for=lambda method, path: None,
        max_request_body_size=1024,
        missing_request_id_error=MalformedRequestError(),
    )


class TestTheStack:
    def test_is_in_the_platform_s_order_outermost_first(self) -> None:
        order: list[object] = [middleware.cls for middleware in _stack()]

        assert order == [
            RequestIdMiddleware,
            BodySizeLimitMiddleware,
            StubAuthMiddleware,
            RateLimitMiddleware,
        ]

    def test_the_request_id_requirement_exempts_what_authentication_does(self) -> None:
        # One declaration of what is public, read off the authentication middleware: two
        # lists would diverge silently, in both directions.
        request_id = _stack()[0]

        assert request_id.kwargs["exempt_paths"] == ("/health",)

    def test_every_middleware_reports_a_refusal_the_same_way(self) -> None:
        for middleware in _stack():
            assert middleware.kwargs["on_rejected"] is log_rejection

    def test_the_caller_s_middleware_is_rebuilt_not_mutated(self) -> None:
        authentication = Middleware(StubAuthMiddleware, public_paths=("/health",))

        _stack(authentication)

        assert "on_rejected" not in authentication.kwargs

    def test_authentication_without_public_paths_is_refused(self) -> None:
        with pytest.raises(TypeError, match="public_paths"):
            _stack(Middleware(StubAuthMiddleware))

    def test_authentication_with_a_rejection_logger_of_its_own_is_refused(self) -> None:
        with pytest.raises(TypeError, match="on_rejected"):
            _stack(Middleware(StubAuthMiddleware, public_paths=(), on_rejected=lambda *_: None))


class _Recorder:
    """A middleware that notes its name on the way in — an order made observable."""

    def __init__(self, app: ASGIApp, /, *, name: str, seen: list[str]) -> None:
        self.app = app
        self._name = name
        self._seen = seen

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self._seen.append(self._name)
        await self.app(scope, receive, send)


async def _plain_asgi_app(scope: Scope, receive: Receive, send: Send) -> None:
    """An application of no framework at all: a bare ASGI callable."""
    assert scope["type"] == "http"
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"reached"})


class TestWrapInEdge:
    def test_the_first_of_the_stack_runs_first(self) -> None:
        seen: list[str] = []
        stack = [Middleware(_Recorder, name=name, seen=seen) for name in ("a", "b", "c")]

        response = AsgiClient(wrap_in_edge(_plain_asgi_app, stack)).get("/")

        assert response.text == "reached"
        assert seen == ["a", "b", "c"]

    def test_an_empty_stack_is_the_application_itself(self) -> None:
        assert wrap_in_edge(_plain_asgi_app, []) is _plain_asgi_app

    def test_the_platform_s_stack_answers_in_front_of_a_plain_asgi_application(self) -> None:
        # No `X-Request-ID`: refused by the outermost middleware, before the application —
        # which has no notion of the header — is ever called.
        client = AsgiClient(wrap_in_edge(_plain_asgi_app, _stack()))

        refused = client.get("/anything")
        public = client.get("/health")
        served = client.get("/anything", headers={"X-Request-ID": "req-1"})

        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "MalformedRequestError"
        assert public.text == "reached"
        assert served.text == "reached"
        assert served.headers["X-Request-ID"] == "req-1"
