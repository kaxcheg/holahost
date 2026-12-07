"""Routes that raise, for `test_errors.py` — the Django stack's counterpart of the routes
`tests/unit/interface/fastapi/test_errors.py` declares on a bare FastAPI app.

A module of its own because Django finds its routes by a module's dotted path
(`ROOT_URLCONF`), and imported by Django itself, after it is set up: the views import
Django REST Framework, which reads Django's settings as it loads.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http.response import HttpResponseBase
from django.urls import path
from holahost_http import InvalidPayloadError, NotFoundError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from domain.exceptions import DomainValidationError

INTERNAL_INVARIANT_MESSAGE = "Total must not be negative (got total=-3)"


def _raising(make: Callable[[], Exception]) -> Callable[..., HttpResponseBase]:
    class Raising(APIView):
        def get(self, request: Request) -> Response:
            raise make()

    return Raising.as_view()


urlpatterns = [
    path("invalid-payload", _raising(lambda: InvalidPayloadError(field="name"))),
    path("not-found", _raising(NotFoundError)),
    # What a value object or entity raises when an invariant no caller could have violated
    # is broken — `field` unset, so nothing upstream translated it.
    path("domain-invariant", _raising(lambda: DomainValidationError(INTERNAL_INVARIANT_MESSAGE))),
    # The other half: the caller's to fix, but the use case did not translate it.
    path(
        "untranslated-field-error",
        _raising(lambda: DomainValidationError("Name must not be empty", field="name")),
    ),
]
