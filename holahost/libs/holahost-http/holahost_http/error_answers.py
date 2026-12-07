"""What an exception is answered with — decided once, for whichever web stack serves the route.

The rules here are the platform's and none of them is a framework's: the MRO walk that answers
an unpublished subclass as its published ancestor, the closed vocabulary that turns everything
else into ``500 InternalError`` with an empty body, the completion event each refusal writes
and the level it is written at. A stack's binding — ``holahost_fastapi``'s exception handlers,
``holahost_django``'s — only decides *which* of these an exception it caught is, and turns the
``ErrorAnswer`` into its framework's response type. Two bindings with their own copy of the
rules would be two contracts.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from holahost_http.asgi import Scope
from holahost_http.errors import (
    INTERNAL_ERROR_CODE,
    InvalidPayloadError,
    PlatformError,
    error_envelope,
)
from holahost_http.observability import log_completion

ErrorContract = Mapping[type[PlatformError], int]
"""What a service publishes: its own error classes, each mapped to a status.

Not a status *per error family* — two errors may answer the same status, and changing a
status is a change to this table alone, never to an exception class.
"""


@dataclass(frozen=True, slots=True)
class ErrorAnswer:
    """A refusal as it goes on the wire, before any framework has shaped it."""

    status: int
    content: dict[str, object]
    headers: Mapping[str, str] | None = None


def _published_as(exc: PlatformError, contract: ErrorContract) -> type[PlatformError] | None:
    """The published error ``exc`` is answered as, or ``None`` if there is none.

    Walks the MRO, most specific class first. Status *and* identity come from the matched
    ancestor, not from ``exc``: a subclass added later has no entry in the service's
    published schema, so answering with its own name would put an identity on the wire that
    the schema does not describe.
    """
    for exc_class in type(exc).__mro__:
        if exc_class in contract:
            return exc_class
    return None


class ErrorAnswers:
    """A service's contract, turned into answers — and the completion event each one writes.

    ``scope`` is the request's ASGI scope throughout — ``request.scope`` under either web
    stack. It is where the edge left the request id, the timer and the caller, and it is the
    one description of a request both frameworks share.

    Raises:
        RuntimeError: ``contract`` has no entry for ``InvalidPayloadError``. A framework's
            own validation can reject a request before any route runs — on a path or query
            parameter too — and this is what it is answered with. Checked at construction.
    """

    def __init__(self, contract: ErrorContract) -> None:
        if InvalidPayloadError not in contract:
            raise RuntimeError(
                "contract has no status for InvalidPayloadError — it is what a request the "
                "framework's own validation refused is answered with, so every service "
                "must publish it"
            )
        self._contract = contract
        self._invalid_payload_status = contract[InvalidPayloadError]

    def platform_error(self, scope: Scope, exc: PlatformError) -> ErrorAnswer:
        """A ``PlatformError`` a route raised: as itself if published, as internal if not."""
        published = _published_as(exc, self._contract)
        if published is None:
            # Unpublished: `str(exc)` can only be an internal message, and the identity
            # would name a class the contract does not list. Both go to the log.
            return self.internal_error(scope, exc)
        status, code = self._contract[published], published.__name__
        _log_failure(scope, outcome=code, status=status, fields=exc.log_fields())
        return ErrorAnswer(
            status=status,
            content=error_envelope(code, str(exc), exc.details_dict()),
            headers=dict(exc.headers()) or None,
        )

    def invalid_payload(self, scope: Scope, field: str) -> ErrorAnswer:
        """A request the framework's own validation rejected, before or instead of a route.

        Built from the error itself: the framework raised its own type, so there is no
        ``InvalidPayloadError`` to catch, and a hand-copied identity and ``details`` shape
        is how one published error silently becomes two answers that disagree.
        """
        error = InvalidPayloadError(field=field)
        _log_failure(scope, outcome=error.code, status=self._invalid_payload_status)
        return ErrorAnswer(
            status=self._invalid_payload_status,
            content=error_envelope(error.code, str(error), error.details_dict()),
        )

    def http_status(
        self,
        scope: Scope,
        *,
        status: int,
        detail: object,
        headers: Mapping[str, str] | None = None,
    ) -> ErrorAnswer:
        """A status the framework itself answers — a routing 404/405.

        A different fact from an application-level ``NotFoundError``, so it keeps the bare
        ``{"detail": ...}`` rather than being dressed as one of the service's errors.
        """
        _log_failure(scope, outcome=str(status), status=status)
        return ErrorAnswer(status=status, content={"detail": detail}, headers=headers)

    def internal_error(
        self, scope: Scope, exc: BaseException, *, headers: Mapping[str, str] | None = None
    ) -> ErrorAnswer:
        """``500 InternalError`` with an empty body; the cause goes to the log alone."""
        # An unpublished `PlatformError` still reports its fields: the body carries nothing,
        # so the event is the only place figures it holds — a spend already charged — survive.
        fields = exc.log_fields() if isinstance(exc, PlatformError) else None
        _log_failure(
            scope,
            outcome=INTERNAL_ERROR_CODE,
            status=500,
            error_reason=str(exc),
            fields=fields,
        )
        return ErrorAnswer(
            status=500,
            content=error_envelope(INTERNAL_ERROR_CODE, "internal error", {}),
            headers=headers,
        )


def _log_failure(
    scope: Scope,
    *,
    outcome: str,
    status: int,
    error_reason: str | None = None,
    fields: Mapping[str, object] | None = None,
) -> None:
    """Write the completion event for a request that was refused.

    ``status`` only sets the level: ``ERROR`` for a 5xx, ``WARNING`` for a 4xx. Metric
    filters match ``$.outcome``, so the level moves no metric — it is for a person.

    ``error_reason`` stays ``None`` for a 4xx, where the diagnostic content is already
    in the envelope's ``details``, and is populated for a 5xx, whose body carries
    nothing.

    The service's own fields come from the route (``add_log_fields``) and from the
    error (``PlatformError.log_fields``), the error's winning on a clash.
    """
    log_completion(
        scope,
        outcome=outcome,
        level=logging.ERROR if status >= 500 else logging.WARNING,
        error_reason=error_reason,
        fields=fields,
    )
