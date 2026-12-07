"""A service-shaped test application: its error vocabulary, its edge, its client.

Importable before Django is set up — nothing here touches Django REST Framework, whose
modules read Django's settings as they are imported. The views live in ``tests.views``,
which Django imports itself, through the URL configuration, on the first request.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from holahost_auth import TOKEN_SCOPE_KEY, TokenContext
from holahost_http import (
    ASGIApp,
    ErrorContract,
    InvalidPayloadError,
    MalformedRequestError,
    Middleware,
    NotFoundError,
    PlatformError,
    Receive,
    Scope,
    Send,
)
from holahost_http.testing import AsgiClient
from holahost_observability import configure_logging

API_BASE_URL = "/api/svc"
HEALTH_PATH = f"{API_BASE_URL}/health"
INTERNAL_DETAIL = "Embedding must be L2-normalized (got norm=0.9993)"
CALLER_HEADER = b"x-test-caller"

HEADERS = {"X-Request-ID": "req-1", "X-Test-Caller": "user-1"}
"""What a request needs to pass the edge: the request id, and a caller for ``StubAuth``."""


class ServiceError(PlatformError):
    """A service's own base — never published, so an instance of it is out of contract."""


class TooLargeError(ServiceError):
    def __init__(self, limit: int, actual: int) -> None:
        super().__init__("too large")
        self.limit = limit
        self.actual = actual

    def details_dict(self) -> dict[str, object]:
        return {"limit": self.limit, "actual": self.actual}


class RetryLaterError(ServiceError):
    """Owes a header, the way a refusal with a known end owes `Retry-After`."""

    def headers(self) -> Mapping[str, str]:
        return {"Retry-After": "42"}


class CountedError(ServiceError):
    """Carries completion-event fields the response must not show."""

    def log_fields(self) -> Mapping[str, object]:
        return {"attempts": 3}


class DerivedNotFoundError(NotFoundError):
    """A subclass nobody put in the table — it must still map to its base's status."""


class DomainInvariantError(ValueError):
    """Stands in for a service's domain-invariant violation: answered 500, silently."""


CONTRACT: ErrorContract = {
    TooLargeError: 413,
    RetryLaterError: 429,
    CountedError: 502,
    InvalidPayloadError: 422,
    NotFoundError: 404,
}

SILENT_500_TYPES: tuple[type[Exception], ...] = (DomainInvariantError,)


class StubAuth:
    """Stands in for `HolahostAuthMiddleware`: same constructor keywords, no JWKS.

    A request carrying ``X-Test-Caller`` gets a caller of that subject in the scope, where
    the real middleware would put the validated token. One without it passes through with
    no caller — which the real middleware never does, and which is exactly the wiring
    defect ``EdgeAuthenticated`` exists to catch.
    """

    def __init__(self, app: ASGIApp, /, *, public_paths: Any = (), **_: Any) -> None:
        self.app = app
        self.public_paths = public_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            for name, value in scope["headers"]:
                if name == CALLER_HEADER:
                    subject = value.decode()
                    scope.setdefault("state", {})[TOKEN_SCOPE_KEY] = TokenContext(
                        subject=subject, client_id="cli-1", roles=(), act=None
                    )
        await self.app(scope, receive, send)


class _NoLimit:
    def check(self, *, client_id: str, subject: str, bucket: str, is_service: bool) -> None:
        return None


def build_app() -> ASGIApp:
    # Imported here: the package's own `__init__` is safe before setup, but this keeps the
    # one place that needs Django configured obvious.
    from holahost_django import create_edge_app

    # Per build, inside the test body: the handler binds whatever `sys.stdout` is when it
    # is installed, and `capsys` swaps that for each test's call phase.
    configure_logging(extra_fields={"attempts", "requested"})
    return create_edge_app(
        authentication=Middleware(StubAuth, public_paths=(HEALTH_PATH,)),
        rate_limiter=_NoLimit(),
        bucket_for=lambda method, path: None,
        max_request_body_size=1024,
        missing_request_id_error=MalformedRequestError(),
    )


def client() -> AsgiClient:
    return AsgiClient(build_app(), raise_app_exceptions=False)
