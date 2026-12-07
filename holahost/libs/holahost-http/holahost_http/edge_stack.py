"""The pre-routing stack, in the one order that works — for any ASGI application.

The middleware in this package are independent of each other and each is usable alone.
What is *not* independent is the sequence they run in:

    RequestId -> BodySize -> Auth -> RateLimit -> routing

That sequence is a platform rule, not a framework's, so it is built here with nothing but
ASGI in sight. Each web stack's binding takes the result as it is: ``holahost_fastapi``
hands it to FastAPI, ``holahost_django`` wraps Django's ASGI application in it. A service
supplies *what* runs, never *when*, whichever framework answers behind the stack.

Why each position is load-bearing, and why these are ASGI middleware rather than something
written inside a framework's request cycle, is in this package's README.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from holahost_http.asgi import ASGIApp, Middleware
from holahost_http.body_limit import BodySizeLimitMiddleware
from holahost_http.errors import PlatformError
from holahost_http.observability import log_rejection
from holahost_http.rate_limit import RateLimiter, RateLimitMiddleware
from holahost_http.request_id import RequestIdMiddleware

PUBLIC_PATHS_KWARG = "public_paths"
ON_REJECTED_KWARG = "on_rejected"


def _public_paths_of(authentication: Middleware) -> tuple[str, ...]:
    """The paths the service's authentication middleware was told to skip.

    Read off the middleware rather than taken as a second argument: two lists diverge
    silently in both directions — a path public to authentication but not to the request-id
    requirement answers 422 to a health check, and the reverse opens a route nobody meant to.
    """
    paths = authentication.kwargs.get(PUBLIC_PATHS_KWARG)
    # `Middleware.kwargs` is untyped by construction, so the shape is checked here.
    if not isinstance(paths, Sequence) or isinstance(paths, str):
        raise TypeError(
            f"the authentication middleware must be built with a keyword "
            f"{PUBLIC_PATHS_KWARG}=<sequence of paths> — the edge reads it to exempt "
            f"the same paths from the X-Request-ID requirement"
        )
    return tuple(str(path) for path in paths)


def edge_stack(
    *,
    authentication: Middleware,
    rate_limiter: RateLimiter,
    bucket_for: Callable[[str, str], str | None],
    max_request_body_size: int,
    missing_request_id_error: PlatformError,
    reported_body_limit: int | None = None,
    missing_request_id_status: int = 422,
) -> list[Middleware]:
    """The four middleware of the platform's edge, outermost first.

    Args:
        authentication: ``Middleware(HolahostAuthMiddleware, config=..., public_paths=...)``.
            Arrives built because the auth library depends on this one and not the other
            way round; where it sits in the stack is decided here. Its ``public_paths`` are
            also what the request-id requirement exempts.
        rate_limiter: The counter consulted before routing.
        bucket_for: ``(method, path) -> bucket | None``. Matched on the raw path, since it
            runs before routing.
        max_request_body_size: The transport cap, in bytes.
        missing_request_id_error: What this service answers with when ``X-Request-ID`` is
            absent. The requirement is the platform's; its name on the wire is not.
        reported_body_limit: What a 413 advertises, where that differs from the transport
            cap because the service checks something inside the body as well.
        missing_request_id_status: The status ``missing_request_id_error`` is answered with.

    Raises:
        TypeError: ``authentication`` was not built with a ``public_paths`` keyword, or was
            built with an ``on_rejected`` — the platform's own is supplied here, so that
            all four middleware report a refusal the same way.
    """
    public_paths = _public_paths_of(authentication)
    if ON_REJECTED_KWARG in authentication.kwargs:
        raise TypeError(
            f"the authentication middleware must not be built with {ON_REJECTED_KWARG}=... "
            f"— the edge gives every middleware the platform's own rejection logger, "
            f"so that a refusal looks the same whichever of them answered"
        )
    on_rejected = log_rejection
    # Rebuilt rather than mutated: the caller's `Middleware` is theirs.
    authenticate = Middleware(
        authentication.cls,
        *authentication.args,
        **{ON_REJECTED_KWARG: on_rejected, **authentication.kwargs},
    )
    return [
        Middleware(
            RequestIdMiddleware,
            missing_header_error=missing_request_id_error,
            status=missing_request_id_status,
            exempt_paths=public_paths,
            on_rejected=on_rejected,
        ),
        Middleware(
            BodySizeLimitMiddleware,
            max_bytes=max_request_body_size,
            reported_limit=reported_body_limit,
            on_rejected=on_rejected,
        ),
        authenticate,
        Middleware(
            RateLimitMiddleware,
            limiter=rate_limiter,
            bucket_for=bucket_for,
            on_rejected=on_rejected,
        ),
    ]


def wrap_in_edge(app: ASGIApp, stack: Sequence[Middleware]) -> ASGIApp:
    """Put ``stack`` in front of ``app``, the first of it outermost.

    For a framework whose application takes no middleware list of its own. Built inside
    out, so that the first entry is the one a request meets first.
    """
    for middleware in reversed(stack):
        app = middleware.cls(app, *middleware.args, **middleware.kwargs)
    return app
