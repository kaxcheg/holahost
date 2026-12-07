"""The completion event: for a request refused before it reached a route, and for one that
reached it — with the fields the route attached along the way.

Middleware answers without ever entering a handler, so nothing downstream would log
these — and they are exactly the outcomes a service's metric filters count
(``RateLimitExceededError``, ``401``, the transport ``413``). The shape is the platform's,
so it lives here rather than being written out again in each service.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from holahost_observability import CORE_LOG_FIELDS, OP_COMPLETED, log_event

from holahost_http.asgi import STATE_KEY, Scope, request_state

_LOG_FIELDS = "log_fields"


def add_log_fields(scope: Scope, **fields: object) -> None:
    """Attach fields to this request's completion event, whichever handler ends up writing it.

    For what a route knows before its use case runs — the model a caller asked for — and an
    error raised from inside the use case would otherwise take out of the event: the exception
    handlers merge these into the line they write. The names have to be in the service's
    log-field allowlist.

    ``scope`` is the request's ASGI scope — ``request.scope`` under either web stack — which is
    what makes one route body serve both.

    Raises:
        ValueError: a name is one of the platform's core fields, which only the platform writes.
    """
    core = sorted(CORE_LOG_FIELDS.intersection(fields))
    if core:
        raise ValueError(f"add_log_fields: {core} are core fields of the completion event")
    state = request_state(scope)
    state[_LOG_FIELDS] = {**state.get(_LOG_FIELDS, {}), **fields}


def request_log_fields(scope: Scope) -> Mapping[str, object]:
    """What the route attached with ``add_log_fields``; empty when it attached nothing."""
    fields: Mapping[str, object] = scope.get(STATE_KEY, {}).get(_LOG_FIELDS, {})
    return fields


def log_completion(
    scope: Scope,
    *,
    outcome: str,
    level: int = logging.INFO,
    error_reason: str | None = None,
    fields: Mapping[str, object] | None = None,
) -> None:
    """Write the completion event of a request that reached a route — its success or a refusal.

    The core is assembled here, the same way for every line, so a filter on ``route`` counts the
    successes a route writes and the refusals its exception handlers write alike. The service's
    own fields are what the route attached (``add_log_fields``) and ``fields``, the latter winning
    on a clash. A service field named like a core one is dropped rather than allowed to fail the
    call: in an exception handler that failure would turn the answer into a traceback.
    """
    # `Any`, not `object`: splatting `object` values past `log_event`'s `level: int` does not
    # type-check.
    service: dict[str, Any] = {
        name: value
        for name, value in {**request_log_fields(scope), **(fields or {})}.items()
        if name not in CORE_LOG_FIELDS
    }
    _log(scope, outcome=outcome, level=level, error_reason=error_reason, service=service)


def log_rejection(scope: Scope, *, outcome: str, detail: str | None = None) -> None:
    """The ``on_rejected`` callback every middleware in this package accepts.

    Reads what earlier middleware left in ``scope["state"]``: the request id and the timer
    are always there (``RequestIdMiddleware`` is outermost), the token only once
    authentication has succeeded — which is why an auth failure logs no ``client_id``.

    Nothing about the event is service-specific — the field allowlist is process state
    ``configure_logging`` sets — so the logger is imported here rather than passed in.
    """
    # WARNING, flat: every outcome this can be handed — a missing header, bad credentials, an
    # over-quota caller, an over-sized body — is the caller's doing and none reaches 5xx.
    _log(scope, outcome=outcome, level=logging.WARNING, error_reason=detail, service={})


def _log(
    scope: Scope,
    *,
    outcome: str,
    level: int,
    error_reason: str | None,
    service: Mapping[str, Any],
) -> None:
    """The completion event's core, read from what the edge left in ``scope["state"]``.

    One assembly for a refusal before routing and for a request that reached a route, so the
    two cannot come to disagree about what a core field is.
    """
    state = scope.get(STATE_KEY, {})
    start = state.get("start_time")
    token = state.get("token")
    log_event(
        OP_COMPLETED,
        level=level,
        route=f"{scope['method']} {scope['path']}",
        outcome=outcome,
        duration_ms=(time.monotonic() - start) * 1000 if start is not None else 0.0,
        request_id=state.get("request_id"),
        client_id=getattr(token, "client_id", None),
        sub=getattr(token, "subject", None),
        # Server-side only. Passed raw — the scrubber runs at the sink.
        error_reason=error_reason,
        **service,
    )
