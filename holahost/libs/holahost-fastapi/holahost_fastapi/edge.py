"""Assembling a FastAPI service's HTTP edge, in the one order that works.

The order itself is not decided here: ``holahost_http.edge_stack`` builds the stack for any
ASGI application, and this function hands it to FastAPI — as ``holahost_django``'s function
of the same name wraps Django's application in it. What this one adds is the two things
that are FastAPI's to get wrong: every router mounted under the base path, and the exception
handlers always registered — both omissions being silent rather than loud.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from fastapi import APIRouter, FastAPI
from holahost_http import ErrorContract, Middleware, PlatformError, RateLimiter, edge_stack
from starlette.middleware import Middleware as StarletteMiddleware

from holahost_fastapi.error_handlers import register_error_handlers


def create_edge_app(
    *,
    title: str,
    description: str,
    api_base_url: str,
    routers: Sequence[APIRouter],
    authentication: Middleware,
    rate_limiter: RateLimiter,
    bucket_for: Callable[[str, str], str | None],
    max_request_body_size: int,
    missing_request_id_error: PlatformError,
    error_contract: ErrorContract,
    silent_500_types: Sequence[type[Exception]] = (),
    reported_body_limit: int | None = None,
    missing_request_id_status: int = 422,
) -> FastAPI:
    """Build the application with the platform's edge already in place.

    Args:
        title: The service's name, as it appears in the generated schema.
        description: What the service is for, plus whatever it wants to tell a consumer
            about its error envelope.
        api_base_url: ``/api/<svc>``. Every router is mounted under it, here and nowhere
            else, so one added later cannot end up outside it by omission.
        routers: The service's routers, health included.
        authentication: ``holahost_http.Middleware(HolahostAuthMiddleware, config=...,
            public_paths=...)``. Arrives built because the auth library depends on the HTTP
            one and not the other way round; where it sits in the stack is decided by
            ``edge_stack``. Its ``public_paths`` are also what the request-id requirement
            exempts.
        rate_limiter: The counter consulted before routing.
        bucket_for: ``(method, path) -> bucket | None``. Matched on the raw path, since it
            runs before routing.
        max_request_body_size: The transport cap, in bytes.
        missing_request_id_error: What this service answers with when ``X-Request-ID`` is
            absent. The requirement is the platform's; its name on the wire is not.
        error_contract: The errors this service publishes and the status each answers
            with — the same table its Django stack passes to ``service_settings``.
        silent_500_types: Extra types answered ``500`` through an ordinary handler rather
            than Starlette's re-raising bare-``Exception`` one.
        reported_body_limit: What a 413 advertises, where that differs from the transport
            cap because the service checks something inside the body as well.
        missing_request_id_status: The status ``missing_request_id_error`` is answered with.

    Raises:
        TypeError: ``authentication`` was not built with a ``public_paths`` keyword, or was
            built with an ``on_rejected`` — the platform's own is supplied by the stack, so
            that all four middleware report a refusal the same way.
        RuntimeError: ``error_contract`` has no status for ``InvalidPayloadError``.
    """
    stack = edge_stack(
        authentication=authentication,
        rate_limiter=rate_limiter,
        bucket_for=bucket_for,
        max_request_body_size=max_request_body_size,
        missing_request_id_error=missing_request_id_error,
        reported_body_limit=reported_body_limit,
        missing_request_id_status=missing_request_id_status,
    )
    app = FastAPI(
        title=title,
        description=description,
        # `middleware=[...]` rather than repeated `add_middleware()` calls: this list is
        # applied outermost-first, in the order it reads, while `add_middleware` prepends.
        # The platform's stack is a list of framework-free descriptions; each becomes the
        # object Starlette takes, naming the same class with the same arguments.
        middleware=[
            StarletteMiddleware(middleware.cls, *middleware.args, **middleware.kwargs)
            for middleware in stack
        ],
    )
    # Registered here rather than left to the caller: an app with its edge in place and no
    # exception mapping answers 500 to everything the service publishes and looks fine.
    register_error_handlers(app, contract=error_contract, silent_500_types=silent_500_types)
    for router in routers:
        app.include_router(router, prefix=api_base_url)
    return app
