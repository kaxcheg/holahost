"""GET <API_BASE_URL>/health. No caller at all — this is the one route the platform's
authentication middleware excludes. Its peer is `interface/fastapi/health.py`.

Under the service's base path like every other route (`holahost_django.urls` applies it),
not at a bare `/health`: the gateway routes `/api/<svc>/*` here *without* rewriting the path,
so a route published at bare `/health` is reachable only from inside the compose network —
never through the gateway, and therefore never by either deploy pipeline's smoke check, which
curls `https://<domain>/api/<svc>/health`.
"""

from __future__ import annotations

from holahost_django import ping_database
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from interface.django import dependencies


class HealthView(APIView):
    """`GET /health`.

    The view clears the platform's authentication and permission classes, which would
    otherwise fail closed without a caller — and its path is the edge's one public path.
    """

    http_method_names = ("get",)
    authentication_classes = ()
    permission_classes = ()

    def get(self, request: Request) -> Response:
        try:
            ping_database()
        except Exception:
            return Response({"status": "unavailable"}, status=503)
        # Resolved via the same `@lru_cache` getter the entry point calls eagerly at
        # startup, so the model loads before the process serves traffic — reaching this
        # line already proves it is loaded; no separate readiness flag needed.
        dependencies.get_embedding_model()
        return Response({"status": "ok"})
