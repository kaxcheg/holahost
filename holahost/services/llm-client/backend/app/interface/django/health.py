"""GET <API_BASE_URL>/health — the one route authentication is excluded from. Its peer is
`interface/fastapi/health.py`.

Under the service's base path like every other route (`holahost_django.urls` applies it),
not at a bare `/health`: the platform gateway routes `/api/llm-client/*` here *without*
rewriting the path, so a route published at bare `/health` is reachable only from inside the
compose network — never through the gateway, and therefore never by either deploy pipeline's
smoke check.

What "ready" means is the service's own decision: reachable storage, a loaded model, a
resolvable configuration. What it must not include is anything that costs money or that
fails when a vendor does — health is not the place to discover an upstream outage.
"""

from __future__ import annotations

import logging

from holahost_django import ping_database
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from config.logging import log_event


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
        except Exception as error:
            # No reason in the body: it goes to the log. A readiness probe is read by
            # machines, and by anyone who can reach the endpoint.
            log_event("health_unavailable", level=logging.WARNING, error_reason=str(error))
            return Response({"status": "unavailable"}, status=503)
        return Response({"status": "ok"})
