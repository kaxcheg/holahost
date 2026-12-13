"""Authentication as ASGI middleware — validation before routing, for either web stack."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from holahost_http import (
    ASGIApp,
    PlatformError,
    Receive,
    RejectionLogger,
    Scope,
    Send,
    request_header,
    request_state,
    send_platform_error,
)

from holahost_auth.config import AuthConfig
from holahost_auth.context import TokenContext
from holahost_auth.exceptions import (
    AuthenticationError,
    AuthenticationUnavailableError,
    JwksUnavailableError,
    UnauthorizedError,
)
from holahost_auth.jwks import build_jwks_client
from holahost_auth.validator import authenticate

# The suppression: ruff's hardcoded-password heuristic fires on the name. This is a dict
# key, and an exported one — it is where a route of either web stack finds the caller.
TOKEN_SCOPE_KEY = "token"  # noqa: S105


class HolahostAuthMiddleware:
    """Validates the bearer token before the request reaches routing.

    Ahead of routing because under either web stack a route is reached too late: FastAPI
    resolves the request body while building the endpoint's arguments, before its
    dependencies run, and Django's ASGI handler reads it before it creates the request — so
    authentication written inside the framework lets every unauthenticated caller spend the
    service's bandwidth and memory on a full upload before being told 401.

    Stores the validated ``TokenContext`` at ``scope["state"]["token"]``, where a route
    (through its stack's ``current_token``) and later middleware such as rate limiting both
    read it — see ``token_in_scope``.

    Failures are answered here, not raised: an exception from middleware flies past the
    framework's exception mapping, which runs inside the stack, and becomes a 500. Both are
    answered in the platform's error envelope — ``401 UnauthorizedError`` and
    ``503 AuthenticationUnavailableError`` — and neither body carries a reason: the cause is
    logged instead.

    Args:
        config: This service's validation configuration.
        public_paths: Exact paths served without authentication — health checks.
        on_rejected: Optional callback used to log a rejection.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        config: AuthConfig,
        public_paths: Sequence[str] = (),
        on_rejected: RejectionLogger | None = None,
    ) -> None:
        self.app = app
        self._config = config
        self._jwks_client = build_jwks_client(config.jwks_url)
        self._public_paths = frozenset(public_paths)
        self._on_rejected = on_rejected

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in self._public_paths:
            await self.app(scope, receive, send)
            return

        authorization = request_header(scope, "Authorization")
        try:
            token = authenticate(authorization, config=self._config, jwks_client=self._jwks_client)
        except AuthenticationError as exc:
            await self._refuse(scope, receive, send, 401, UnauthorizedError(), exc.reason)
            return
        except JwksUnavailableError as exc:
            # An unreachable or malformed JWKS endpoint would reject every otherwise
            # valid token. Reporting that as 401 would dress a live incident up as a
            # wave of bad credentials.
            await self._refuse(
                scope, receive, send, 503, AuthenticationUnavailableError(), exc.reason
            )
            return

        request_state(scope)[TOKEN_SCOPE_KEY] = token
        await self.app(scope, receive, send)

    async def _refuse(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        status: int,
        error: PlatformError,
        reason: str,
    ) -> None:
        """Answer with ``error`` in the platform's envelope; ``reason`` goes to the log only."""
        if self._on_rejected is not None:
            self._on_rejected(scope, outcome=error.code, detail=reason)
        await send_platform_error(scope, receive, send, status=status, error=error)


def token_in_scope(scope: Scope) -> TokenContext | None:
    """The caller ``HolahostAuthMiddleware`` validated for this request, or ``None``.

    ``None`` when the middleware did not authenticate the request: it is not in the stack,
    or the path is one of its ``public_paths``. Never validates anything itself.
    """
    token = scope.get("state", {}).get(TOKEN_SCOPE_KEY)
    # cast rather than isinstance: the middleware above is the only writer of this key,
    # and an assert would be stripped under `-O` exactly where it was meant to hold.
    return cast(TokenContext | None, token)


def validated_token(scope: Scope) -> TokenContext:
    """The caller's validated ``TokenContext`` — what a route that needs a caller asks for.

    What each web stack's ``current_token`` is built on, so that the two cannot come to
    disagree about what an unauthenticated route is.

    Raises:
        RuntimeError: the route is not covered by ``HolahostAuthMiddleware`` (or is listed
            among its ``public_paths``). A wiring mistake, not a caller error — it must not
            be answered with 401, which would report a service defect as bad credentials.
    """
    token = token_in_scope(scope)
    if token is None:
        raise RuntimeError(
            f"no validated token for {scope['method']} {scope['path']} — the route reads "
            f"the caller but HolahostAuthMiddleware did not authenticate the request "
            f"(missing from the edge, or the path is listed in public_paths)"
        )
    return token
