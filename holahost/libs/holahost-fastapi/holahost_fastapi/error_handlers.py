"""Exception -> HTTP response mapping, bound to FastAPI.

The machinery is the platform's; the vocabulary is the service's. A service passes its
``contract`` — the errors it publishes and the status each answers with — and membership in
it decides the status, whether the caller learns anything, and whether the identity reaches
the wire. Anything absent is answered ``500 InternalError`` with an empty body, which keeps
the published vocabulary closed while Python's exception space stays open.

What each exception is answered with is decided in ``holahost_http.ErrorAnswers``, which
no framework owns. This module is FastAPI's binding of it — the peer of
``holahost_django.error_handlers``: which of FastAPI's and Starlette's exception types is
which answer, and where a handler has to be registered for the answer to come out as
intended.

Covers what is raised inside a route. The checks that run *before* routing — request id,
body size, rate limit, authentication — answer for themselves: these handlers are bound to
Starlette's ``ExceptionMiddleware``, which sits inside the middleware stack, so nothing
raised in middleware reaches them.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from holahost_http import (
    REQUEST_ID_HEADER,
    ErrorAnswer,
    ErrorAnswers,
    ErrorContract,
    PlatformError,
    request_state,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

BODY_FIELD = "body"
"""The ``details.field`` of a request refused as a whole rather than for one of its fields."""

_JSON_INVALID = "json_invalid"


def _refused_field(exc: RequestValidationError) -> str:
    """The name ``InvalidPayloadError.field`` reports for a request FastAPI refused.

    The innermost element of the first error's location — the field's own name — with one
    exception. A body that is not JSON at all is located by FastAPI at the character
    offset where parsing stopped, so the innermost element is a number that names no
    field; it is reported as the body, which is what failed.
    """
    errors = exc.errors()
    if not errors or errors[0].get("type") == _JSON_INVALID:
        return BODY_FIELD
    return str(errors[0]["loc"][-1])


def _response(answer: ErrorAnswer) -> JSONResponse:
    return JSONResponse(
        status_code=answer.status,
        content=answer.content,
        headers=dict(answer.headers) if answer.headers else None,
    )


def register_error_handlers(
    app: FastAPI,
    *,
    contract: ErrorContract,
    silent_500_types: Sequence[type[Exception]] = (),
) -> None:
    """Register every exception -> response mapping a service needs.

    Args:
        app: The application to register on.
        contract: This service's published errors and their statuses.
        silent_500_types: Extra exception types answered ``500 InternalError`` through an
            ordinary handler, keeping them out of Starlette's bare-``Exception`` path: that
            one is bound to ``ServerErrorMiddleware``, which **re-raises** after writing the
            response, so uvicorn prints a traceback outside the JSON log and its scrubbing.

    Raises:
        RuntimeError: ``contract`` has no entry for ``InvalidPayloadError``. Framework
            validation can reject a request before any route runs — on a path or query
            parameter too — and this is what it is answered with. Checked at registration.
    """
    answers = ErrorAnswers(contract)

    @app.exception_handler(PlatformError)
    def handle_platform_error(request: Request, exc: PlatformError) -> JSONResponse:
        return _response(answers.platform_error(request.scope, exc))

    for silent_type in silent_500_types:

        @app.exception_handler(silent_type)
        def handle_silent_500(request: Request, exc: Exception) -> JSONResponse:
            return _response(answers.internal_error(request.scope, exc))

    @app.exception_handler(RequestValidationError)
    def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 422 rather than 400: by RFC 9110 §15.5.1 a 400 is broken syntax or framing,
        # while 422 (RFC 4918 §11.2) is a syntactically correct request whose content
        # could not be processed. Matches FastAPI's own default status for this error.
        return _response(answers.invalid_payload(request.scope, _refused_field(exc)))

    @app.exception_handler(StarletteHTTPException)
    def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Safety net for HTTPExceptions no handler above covers — Starlette's routing
        # 404/405, a different fact from an application-level `NotFoundError`.
        return _response(
            answers.http_status(
                request.scope, status=exc.status_code, detail=exc.detail, headers=exc.headers
            )
        )

    @app.exception_handler(Exception)
    def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # The header is echoed explicitly here: Starlette binds a bare `Exception`
        # handler to the outermost `ServerErrorMiddleware`, outside the user middleware,
        # so this one response never flows back through `RequestIdMiddleware`.
        request_id = request_state(request.scope).get("request_id")
        headers = {REQUEST_ID_HEADER: request_id} if request_id is not None else None
        return _response(answers.internal_error(request.scope, exc, headers=headers))
