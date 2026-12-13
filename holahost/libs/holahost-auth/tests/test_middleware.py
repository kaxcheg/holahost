from collections.abc import Callable
from typing import Any

import pytest
from holahost_http import ASGIApp, Middleware, Scope, wrap_in_edge
from holahost_http.testing import AsgiClient, JsonRoutes

from holahost_auth.config import AuthConfig
from holahost_auth.middleware import HolahostAuthMiddleware, token_in_scope, validated_token

UNREACHABLE_JWKS = AuthConfig(
    jwks_url="http://127.0.0.1:1/jwks.json",
    expected_algorithm="RS256",
    expected_issuer="auth",
    expected_audience="rag-documents",
    jwt_clock_skew_seconds=30,
)


def _routes() -> JsonRoutes:
    routes = JsonRoutes()

    @routes.get("/protected")
    def protected(scope: Scope, body: bytes) -> dict[str, str]:
        caller = validated_token(scope)
        return {"subject": caller.subject, "client_id": caller.client_id}

    @routes.get("/health")
    def health(scope: Scope, body: bytes) -> dict[str, object]:
        return {"status": "ok", "caller": token_in_scope(scope)}

    return routes


def build_app(config: AuthConfig, on_rejected: Any = None) -> ASGIApp:
    """A consuming service's whole wiring: one middleware, no exception mapping.

    Nothing behind the middleware knows `AuthenticationError`/`JwksUnavailableError`, and
    that is the point — the middleware answers before routing, so those exceptions never
    leave it.
    """
    return wrap_in_edge(
        _routes(),
        [
            Middleware(
                HolahostAuthMiddleware,
                config=config,
                public_paths=("/health",),
                on_rejected=on_rejected,
            )
        ],
    )


def test_valid_token_reaches_the_route(
    config: AuthConfig, make_token: Callable[..., str], base_claims: dict[str, Any]
) -> None:
    client = AsgiClient(build_app(config))
    token = make_token(kid="kid-1", claims={**base_claims, "sub": "u", "client_id": "c"})
    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == {"subject": "u", "client_id": "c"}


def test_the_header_name_is_matched_whatever_its_case(
    config: AuthConfig, make_token: Callable[..., str], base_claims: dict[str, Any]
) -> None:
    token = make_token(kid="kid-1", claims={**base_claims, "sub": "u", "client_id": "c"})
    response = AsgiClient(build_app(config)).get(
        "/protected", headers={"authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200


def test_missing_token_returns_401_without_reason_in_body(config: AuthConfig) -> None:
    client = AsgiClient(build_app(config))
    response = client.get("/protected")
    assert response.status_code == 401
    # The platform's envelope, like every other refusal of the edge — and nothing in it
    # that tells one failed validation from another.
    assert response.json() == {
        "error": {"code": "UnauthorizedError", "message": "unauthorized", "details": {}}
    }
    assert "reason" not in response.text and "missing" not in response.text.lower()


def test_public_path_is_reachable_without_a_token(config: AuthConfig) -> None:
    response = AsgiClient(build_app(config)).get("/health")
    assert response.status_code == 200
    # Not authenticated, and it says so: a public route has no caller to read.
    assert response.json() == {"status": "ok", "caller": None}


def test_jwks_unavailable_returns_503_not_401(
    make_token: Callable[..., str], base_claims: dict[str, Any]
) -> None:
    client = AsgiClient(build_app(UNREACHABLE_JWKS))
    token = make_token(kid="kid-1", claims={**base_claims, "sub": "u", "client_id": "c"})
    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "AuthenticationUnavailableError",
            "message": "authentication unavailable",
            "details": {},
        }
    }


def test_rejection_is_reported_to_the_logger(config: AuthConfig) -> None:
    """A request refused before routing still has to produce the caller's log line —
    nothing downstream of the middleware runs to write one."""
    recorded: list[tuple[str, str | None]] = []

    def on_rejected(scope: Scope, *, outcome: str, detail: str | None = None) -> None:
        recorded.append((outcome, detail))

    client = AsgiClient(build_app(config, on_rejected=on_rejected))
    client.get("/protected")

    assert len(recorded) == 1
    outcome, detail = recorded[0]
    # The refusal's identity on the wire, as for every other error the edge answers.
    assert outcome == "UnauthorizedError"
    assert detail  # the cause is reported to the service, never to the caller
    assert detail not in client.get("/protected").text


def test_route_without_the_middleware_is_a_wiring_error_not_a_401() -> None:
    """An unauthenticated route reported as 401 would blame the caller for a defect."""
    with pytest.raises(RuntimeError, match="HolahostAuthMiddleware") as refused:
        AsgiClient(_routes()).get("/protected")

    # The route is named, so the wiring mistake is found without a debugger.
    assert "GET /protected" in str(refused.value)
