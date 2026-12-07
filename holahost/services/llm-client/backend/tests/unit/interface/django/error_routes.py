"""Routes that raise, for `test_errors.py` — the Django stack's counterpart of the routes
`tests/unit/interface/fastapi/test_errors.py` declares on a bare FastAPI app, over the same
cases (`tests/_support/errors.py`).

A module of its own because Django finds its routes by a module's dotted path
(`ROOT_URLCONF`), and imported by Django itself, after it is set up: the views import
Django REST Framework, which reads Django's settings as it loads.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http.response import HttpResponseBase
from django.urls import path
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from tests._support.errors import RAISED


def _raising(make: Callable[[], Exception]) -> Callable[..., HttpResponseBase]:
    class Raising(APIView):
        def get(self, request: Request) -> Response:
            raise make()

    return Raising.as_view()


urlpatterns = [path(route.lstrip("/"), _raising(make)) for route, make in RAISED.items()]
