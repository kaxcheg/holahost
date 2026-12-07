"""The test application's views. Imported by Django, after it is set up."""

from __future__ import annotations

from holahost_http import NotFoundError, add_log_fields, log_completion
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from holahost_django.auth import current_token, edge_scope
from holahost_django.fields import (
    StrictCharField,
    StrictFloatField,
    StrictIntegerField,
    StrictSerializer,
)
from tests.support import (
    INTERNAL_DETAIL,
    CountedError,
    DerivedNotFoundError,
    DomainInvariantError,
    RetryLaterError,
    ServiceError,
    TooLargeError,
)


class Health(APIView):
    authentication_classes = ()
    permission_classes = ()

    def get(self, request: Request) -> Response:
        return Response({"status": "ok"})


class WhoAmI(APIView):
    def get(self, request: Request) -> Response:
        token = current_token(request)
        return Response({"subject": token.subject, "same_as_auth": request.auth is token})


class TooLarge(APIView):
    def get(self, request: Request) -> Response:
        raise TooLargeError(limit=100, actual=200)


class RetryLater(APIView):
    def get(self, request: Request) -> Response:
        raise RetryLaterError("later")


class Counted(APIView):
    def get(self, request: Request) -> Response:
        add_log_fields(edge_scope(request), requested="fast")
        raise CountedError("gave up")


class Success(APIView):
    def get(self, request: Request) -> Response:
        scope = edge_scope(request)
        add_log_fields(scope, requested="fast")
        log_completion(scope, outcome="success", fields={"attempts": 1})
        return Response({"ok": True})


class NotFound(APIView):
    def get(self, request: Request) -> Response:
        raise NotFoundError


class DerivedNotFound(APIView):
    def get(self, request: Request) -> Response:
        raise DerivedNotFoundError


class Unpublished(APIView):
    def get(self, request: Request) -> Response:
        raise ServiceError(INTERNAL_DETAIL)


class DomainInvariant(APIView):
    def get(self, request: Request) -> Response:
        raise DomainInvariantError(INTERNAL_DETAIL)


class Boom(APIView):
    def get(self, request: Request) -> Response:
        raise RuntimeError("unexpected")


class _Item(StrictSerializer):
    role = StrictCharField()


class _Body(StrictSerializer):
    x = StrictIntegerField()
    title = StrictCharField(required=False)
    ratio = StrictFloatField(required=False, allow_null=True)
    items = _Item(many=True, required=False)


class Validated(APIView):
    def post(self, request: Request) -> Response:
        body = _Body(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(body.validated_data)
