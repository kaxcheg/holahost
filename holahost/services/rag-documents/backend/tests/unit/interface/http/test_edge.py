"""Unit tests for this service's edge policy, with no web framework in sight.

The point of these is *ordering*. Each of the four checks is easy to get right on its
own; what the platform contract fixes is which one wins when several would fail, and —
the reason any of this is middleware at all — that none of them waits for the request
body to be read first.

The edge is ASGI and stands in front of whichever stack serves, so it is tested in front
of an application that is neither: the service's own values (`interface/http/edge.py`),
handed to the platform's stack builder exactly as each stack's `app.py` hands them.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from holahost_auth import TokenContext, UnauthorizedError
from holahost_http import (
    ASGIApp,
    Middleware,
    Receive,
    RejectionLogger,
    Scope,
    Send,
    edge_stack,
    send_platform_error,
    wrap_in_edge,
)
from holahost_http.testing import AsgiClient, JsonRoutes
from tests._support.fakes import FakeRateLimiter

from application.limits import MAX_UPLOAD_SIZE
from config.logging import configure_logging
from interface.http.api_base import API_BASE_URL
from interface.http.edge import (
    HEALTH_PATH,
    MAX_REQUEST_BODY_SIZE,
    MISSING_REQUEST_ID_ERROR,
    REPORTED_UPLOAD_LIMIT,
    bucket_for,
)

_TOKEN = TokenContext(subject="user-123", client_id="cli-1", roles=(), act=None)
_DOCUMENTS = f"{API_BASE_URL}/documents"
_HEADERS = {"X-Request-ID": "test-request-id"}


class StubAuthMiddleware:
    """Stands in for `HolahostAuthMiddleware`: same keywords, same scope key, no JWKS.

    Occupies the real one's slot in the stack so the surrounding order is the real
    order — the alternative, dropping auth from the stack under test, would leave the
    ordering claims untested exactly where they matter.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        public_paths: Any = (),
        on_rejected: RejectionLogger | None = None,
        accepts: bool = True,
    ) -> None:
        self.app = app
        self._public_paths = frozenset(public_paths)
        self._on_rejected = on_rejected
        self._accepts = accepts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"] in self._public_paths:
            await self.app(scope, receive, send)
            return
        if not self._accepts:
            error = UnauthorizedError()
            if self._on_rejected is not None:
                self._on_rejected(scope, outcome=error.code, detail="stub rejects")
            await send_platform_error(scope, receive, send, status=401, error=error)
            return
        scope.setdefault("state", {})["token"] = _TOKEN
        await self.app(scope, receive, send)


def build_app(
    *, accepts_auth: bool = True, rate_limiter: FakeRateLimiter | None = None
) -> tuple[ASGIApp, list[int]]:
    """The production edge, with auth stubbed. Records bytes that reached the route."""
    read_sizes: list[int] = []
    routes = JsonRoutes()

    @routes.post(_DOCUMENTS)
    def create(scope: Scope, body: bytes) -> dict[str, int]:
        read_sizes.append(len(body))
        return {"ok": 1}

    @routes.get(HEALTH_PATH)
    def health(scope: Scope, body: bytes) -> dict[str, str]:
        return {"status": "ok"}

    # The arguments each stack's `app.py` passes, to the builder both stacks' bindings use.
    stack = edge_stack(
        authentication=Middleware(
            StubAuthMiddleware, public_paths=(HEALTH_PATH,), accepts=accepts_auth
        ),
        rate_limiter=rate_limiter or FakeRateLimiter(),
        bucket_for=bucket_for,
        max_request_body_size=MAX_REQUEST_BODY_SIZE,
        reported_body_limit=REPORTED_UPLOAD_LIMIT,
        missing_request_id_error=MISSING_REQUEST_ID_ERROR,
    )
    return wrap_in_edge(routes, stack), read_sizes


class TestBucketMapping:
    def test_create_and_replace_are_ingest(self) -> None:
        assert bucket_for("POST", _DOCUMENTS) == "ingest"
        assert bucket_for("PUT", f"{_DOCUMENTS}/doc-1") == "ingest"

    def test_search_is_a_read_despite_being_a_post(self) -> None:
        # Buckets split by what the operation costs, not by the verb.
        assert bucket_for("POST", f"{_DOCUMENTS}/doc-1/search") == "read"

    def test_delete_is_a_read(self) -> None:
        assert bucket_for("DELETE", f"{_DOCUMENTS}/doc-1") == "read"

    def test_reading_a_document_has_a_bucket_of_its_own(self) -> None:
        # What the two-phase contract makes a caller repeat: following uploads must not
        # spend what it has for searching.
        assert bucket_for("GET", f"{_DOCUMENTS}/doc-1") == "status"

    def test_health_is_not_limited(self) -> None:
        assert bucket_for("GET", HEALTH_PATH) is None


class TestRequestIdRequired:
    def test_missing_request_id_returns_422(self) -> None:
        app, _ = build_app()
        response = AsgiClient(app).post(_DOCUMENTS, files={"file": ("a.txt", b"x")})

        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "MalformedRequestError"
        # Mute on purpose: this is the one error answered before auth, and naming the
        # header would tell an unintended caller how to get past the check.
        assert body["error"]["details"] == {}
        assert "X-Request-ID" not in response.text

    def test_request_id_check_runs_before_auth(self) -> None:
        # Both would fail; the transport contract comes first, so a caller that
        # broke it hears about that rather than about its credentials.
        app, _ = build_app(accepts_auth=False)
        response = AsgiClient(app).post(_DOCUMENTS, files={"file": ("a.txt", b"x")})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "MalformedRequestError"

    def test_health_is_exempt(self) -> None:
        app, _ = build_app()
        assert AsgiClient(app).get(HEALTH_PATH).status_code == 200


class TestBodyIsNotReadBeforeTheChecks:
    def test_oversized_body_is_refused_unread(self) -> None:
        app, read_sizes = build_app()
        response = AsgiClient(app).post(
            _DOCUMENTS,
            content=b"x" * (MAX_REQUEST_BODY_SIZE + 1),
            headers={**_HEADERS, "Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 413
        assert read_sizes == []
        body = response.json()
        assert body["error"]["code"] == "PayloadTooLargeError"
        # The number a caller can act on is the service's own file limit, not the
        # derived transport cap: `UploadTooLargeError` — the other raise site of this
        # very code — reports exactly this, and a client that trimmed to the cap
        # instead got past the middleware only to be refused again by that check.
        assert body["error"]["details"]["limit"] == MAX_UPLOAD_SIZE
        assert REPORTED_UPLOAD_LIMIT == MAX_UPLOAD_SIZE < MAX_REQUEST_BODY_SIZE

    def test_anonymous_upload_is_refused_without_being_read(self) -> None:
        """What this layer exists for: under either stack the framework reads the body
        before a route can object — FastAPI while it resolves the form, Django before it
        creates the request — so a check written inside it would receive an
        unauthenticated 50 MiB POST in full before answering 401."""
        app, read_sizes = build_app(accepts_auth=False)

        def chunks() -> Iterator[bytes]:
            for _ in range(64):
                yield b"x" * 1024

        response = AsgiClient(app).post(_DOCUMENTS, content=chunks(), headers=_HEADERS)

        assert response.status_code == 401
        assert read_sizes == []

    def test_over_quota_caller_is_refused_without_being_read(self) -> None:
        app, read_sizes = build_app(rate_limiter=FakeRateLimiter(should_raise=True))

        def chunks() -> Iterator[bytes]:
            for _ in range(64):
                yield b"x" * 1024

        response = AsgiClient(app).post(_DOCUMENTS, content=chunks(), headers=_HEADERS)

        assert response.status_code == 429
        assert response.headers["Retry-After"] == "30"
        assert response.json()["error"]["code"] == "RateLimitExceededError"
        assert read_sizes == []


class TestRateLimitWiring:
    def test_identity_kind_reaches_the_limiter(self) -> None:
        limiter = FakeRateLimiter()
        app, _ = build_app(rate_limiter=limiter)
        AsgiClient(app).post(_DOCUMENTS, files={"file": ("a.txt", b"x")}, headers=_HEADERS)

        assert limiter.calls == [("cli-1", "user-123", "ingest", False)]

    def test_health_never_reaches_the_limiter(self) -> None:
        limiter = FakeRateLimiter()
        app, _ = build_app(rate_limiter=limiter)
        AsgiClient(app).get(HEALTH_PATH)

        assert limiter.calls == []


class TestRejectionsAreLoggedAtWarning:
    """Every outcome the edge can refuse with is the caller's own doing — visible, but not
    the service failing, so `WARNING` rather than `INFO`."""

    def test_a_refused_request_logs_at_warning(self, capsys: pytest.CaptureFixture[str]) -> None:
        configure_logging()
        app, _ = build_app()

        AsgiClient(app).post(_DOCUMENTS, files={"file": ("a.txt", b"x")})

        line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert line["level"] == "WARNING"
        assert line["outcome"] == "MalformedRequestError"
