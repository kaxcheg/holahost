"""Exception -> HTTP response mapping, bound to Django REST Framework.

What each exception is answered with is decided in ``holahost_http.ErrorAnswers``, which
no framework owns. This module is Django's binding of it — the peer of
``holahost_fastapi.error_handlers``: which of DRF's and Django's exception types is which
answer, and the handlers Django calls for what it answers by itself.

Covers what is raised inside a view. The checks that run *before* routing — request id,
body size, rate limit, authentication — answer for themselves, in the edge around the
application.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from holahost_http import ErrorAnswer, ErrorAnswers, PlatformError, Scope, request_header
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.settings import api_settings

from holahost_django.auth import edge_scope
from holahost_django.edge import ERROR_CONTRACT_SETTING, SILENT_500_TYPES_SETTING

BODY_FIELD = "body"
"""The ``details.field`` of a request refused as a whole — a body that is not JSON, or not
an object — which is what the FastAPI stack names it too."""


def first_error_field(detail: object, *, parent: str = BODY_FIELD) -> str:
    """The name ``InvalidPayloadError.field`` reports for a DRF validation error.

    The innermost name of the first error, in declaration order — the rule the FastAPI
    stack applies to a Pydantic error's location, so one malformed request is answered
    with one ``details.field`` whichever stack served it. An error that belongs to no
    field of its own (``non_field_errors``: a body that is not an object) is reported
    under its container's name, and a list element under its index.
    """
    if isinstance(detail, Mapping):
        for key, value in detail.items():
            name = parent if key == api_settings.NON_FIELD_ERRORS_KEY else str(key)
            return first_error_field(value, parent=name)
        return parent
    if isinstance(detail, list):
        for index, item in enumerate(detail):
            if isinstance(item, str):
                # A list of messages: the error is the parent's own.
                return parent
            if item:
                # One entry per element of a nested list; empty for those that passed.
                return first_error_field(item, parent=str(index))
    return parent


def _answers() -> ErrorAnswers:
    return ErrorAnswers(getattr(settings, ERROR_CONTRACT_SETTING))


def _response(answer: ErrorAnswer) -> Response:
    return Response(
        answer.content,
        status=answer.status,
        headers=dict(answer.headers) if answer.headers else None,
    )


def exception_handler(exc: Exception, context: Mapping[str, Any]) -> Response | None:
    """DRF's ``EXCEPTION_HANDLER``: an exception raised in a view -> the error envelope.

    Returns ``None`` for an exception that is none of the cases below. DRF then re-raises
    it, Django logs the traceback and answers through ``server_error`` — which is what the
    FastAPI stack does with an exception nobody mapped: ``500 InternalError`` on the wire,
    the traceback in the log. The types a service names in ``silent_500_types`` are
    answered here instead, so that their cause reaches the log through the completion
    event alone.
    """
    request = context.get("request")
    if request is None:
        return None
    scope = edge_scope(request)
    answers = _answers()

    if isinstance(exc, PlatformError):
        return _response(answers.platform_error(scope, exc))
    if isinstance(exc, tuple(getattr(settings, SILENT_500_TYPES_SETTING))):
        return _response(answers.internal_error(scope, exc))
    if isinstance(exc, exceptions.ValidationError):
        return _response(answers.invalid_payload(scope, first_error_field(exc.detail)))
    if isinstance(exc, exceptions.ParseError) and _is_multipart(scope):
        # Broken multipart framing — a missing boundary, a part cut short. Not a field
        # that failed validation but a body that is not a form at all, which is what a
        # 400 means and what the FastAPI stack answers it with.
        return _response(_http_status(answers, scope, HTTPStatus.BAD_REQUEST))
    if isinstance(exc, exceptions.ParseError | exceptions.UnsupportedMediaType):
        # A body that could not be read as what the route takes. The FastAPI stack meets
        # the same request as a validation error on the body as a whole.
        return _response(answers.invalid_payload(scope, BODY_FIELD))
    if isinstance(exc, Http404):
        return _response(_http_status(answers, scope, HTTPStatus.NOT_FOUND))
    if isinstance(exc, exceptions.APIException):
        # What DRF answers by itself — a 405 for a method the view does not define. Kept
        # as a bare status, like a routing 404: a different fact from a service's error.
        return _response(_http_status(answers, scope, HTTPStatus(exc.status_code)))
    return None


def _is_multipart(scope: Scope) -> bool:
    return (request_header(scope, "Content-Type") or "").lower().startswith("multipart/")


def _http_status(answers: ErrorAnswers, scope: Scope, status: HTTPStatus) -> ErrorAnswer:
    # The reason phrase, which is also how the FastAPI stack words the same answers.
    return answers.http_status(scope, status=status.value, detail=status.phrase)


def _django_response(answer: ErrorAnswer) -> HttpResponse:
    return JsonResponse(
        answer.content,
        status=answer.status,
        headers=dict(answer.headers) if answer.headers else None,
    )


def not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    """``handler404``: a path no route matches."""
    return _django_response(_http_status(_answers(), edge_scope(request), HTTPStatus.NOT_FOUND))


def bad_request(request: HttpRequest, exception: Exception) -> HttpResponse:
    """``handler400``: a request Django itself refused as malformed."""
    return _django_response(_http_status(_answers(), edge_scope(request), HTTPStatus.BAD_REQUEST))


def permission_denied(request: HttpRequest, exception: Exception) -> HttpResponse:
    """``handler403``: Django's own ``PermissionDenied``, which nothing here raises."""
    return _django_response(_http_status(_answers(), edge_scope(request), HTTPStatus.FORBIDDEN))


def server_error(request: HttpRequest) -> HttpResponse:
    """``handler500``: an exception nothing mapped — ``500 InternalError``, empty body.

    Django has already logged the traceback by the time it calls this. The completion
    event is written here, with the reason, so the request is counted like any other.
    """
    # Django calls the handler while the exception is being handled, and passes no
    # argument for it; `exc_info` is how it is reached.
    exc = sys.exc_info()[1] or RuntimeError("unhandled exception")
    return _django_response(_answers().internal_error(edge_scope(request), exc))
