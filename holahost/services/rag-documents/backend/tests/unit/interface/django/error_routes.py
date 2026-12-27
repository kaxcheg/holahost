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
from holahost_http import NotFoundError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.exceptions import (
    ApplicationError,
    DocumentNotReadyError,
    IndexingUnavailableError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from domain.exceptions import ChunkCountExceededError, DomainValidationError

INTERNAL_INVARIANT_MESSAGE = "Embedding must be L2-normalized (got norm=0.9993)"


def _raising(make: Callable[[], Exception]) -> Callable[..., HttpResponseBase]:
    class Raising(APIView):
        def get(self, request: Request) -> Response:
            raise make()

    return Raising.as_view()


urlpatterns = [
    path("upload-too-large", _raising(lambda: UploadTooLargeError(limit=100, actual=200))),
    path(
        "unsupported-media-type",
        _raising(lambda: UnsupportedMediaTypeError(allowed=("application/pdf",))),
    ),
    path("not-ready", _raising(lambda: DocumentNotReadyError(status="pending"))),
    path("indexing-unavailable", _raising(IndexingUnavailableError)),
    path("not-found", _raising(NotFoundError)),
    # No production code constructs one; the handler must still not leak it.
    path("unmapped", _raising(lambda: ApplicationError(INTERNAL_INVARIANT_MESSAGE))),
    # What a VO/entity raises when an invariant no caller could have violated is broken —
    # `field` unset, so nothing upstream translated it.
    path("domain-invariant", _raising(lambda: DomainValidationError(INTERNAL_INVARIANT_MESSAGE))),
    # The other half: client-fixable, but the use case forgot to translate it.
    path(
        "untranslated-field-error",
        _raising(lambda: DomainValidationError("DocumentName must not be empty", field="name")),
    ),
    # The subclass a use case is supposed to catch and turn into TooManyChunksError.
    path("untranslated-chunk-count", _raising(lambda: ChunkCountExceededError(limit=500))),
]
