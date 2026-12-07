"""GET <API_BASE_URL>/health — the one route authentication is excluded from. Its peer is
`interface/django/health.py`.

Under the service's base path like every other route (`app.py` applies it), not at a bare
`/health`: the platform gateway routes `/api/<svc>/*` here *without* rewriting the path, so
a route published at bare `/health` is reachable only from inside the compose network —
never through the gateway, and therefore never by either deploy pipeline's smoke check.

What "ready" means is the service's own decision: reachable storage, a loaded model, a
resolvable configuration. What it must not include is anything that costs money or that
fails when a vendor does — health is not the place to discover an upstream outage.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from holahost_sqlalchemy import ping_database
from sqlalchemy import Engine

from config.logging import log_event
from interface.fastapi.dependencies import get_engine
from interface.fastapi.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health(engine: Annotated[Engine, Depends(get_engine)]) -> HealthResponse | JSONResponse:
    try:
        ping_database(engine)
    except Exception as error:
        # No reason in the body: it goes to the log. A readiness probe is read by machines,
        # and by anyone who can reach the endpoint.
        log_event("health_unavailable", level=logging.WARNING, error_reason=str(error))
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return HealthResponse(status="ok")
