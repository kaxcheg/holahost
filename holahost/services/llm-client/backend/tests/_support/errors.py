"""The errors a route raises in the two stacks' `test_errors.py` — the same cases, declared
once.

No framework here. Each test serves these from routes declared the way its own stack
declares routes, which is the only part that differs.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from holahost_http import InvalidPayloadError, NotFoundError, PlatformError

from application.exceptions import (
    BudgetExhaustedError,
    ContentRefusedError,
    ContextOverflowError,
    DuplicateRequestError,
    RequestTooSlowForSyncError,
    UnknownModelError,
    UpstreamLlmError,
    UsageNotRecordedError,
)
from application.ports.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    ProviderRejectedRequestError,
    StorageUnavailableError,
)
from domain.exceptions import DomainValidationError
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.idempotency_state import IdempotencyState

INTERNAL_INVARIANT_MESSAGE = "Total must not be negative (got total=-3)"

PUBLISHED: dict[str, PlatformError] = {
    "/invalid-payload": InvalidPayloadError(field="messages"),
    "/unknown-model": UnknownModelError(requested="huge", available_aliases=["fast"]),
    "/context-overflow": ContextOverflowError(max_context=10, estimated=20),
    "/too-slow": RequestTooSlowForSyncError(max_tokens_allowed=100, budget_seconds=20.0),
    "/duplicate": DuplicateRequestError(state=IdempotencyState.IN_FLIGHT),
    "/budget-exhausted": BudgetExhaustedError(
        scope=BudgetScope.CLIENT, resets_at=datetime.now(tz=UTC) + timedelta(hours=2)
    ),
    "/content-refused": ContentRefusedError(
        provider="anthropic", model="m", input_tokens=40, output_tokens=0
    ),
    "/upstream": UpstreamLlmError(attempts=2, upstream_status=None, provider_timeouts=2),
}
"""Path -> the published error a route at it raises: one per row of `ERROR_CONTRACT`."""

PUBLISHED_STATUSES: dict[str, int] = {
    "/invalid-payload": 422,
    "/unknown-model": 400,
    "/context-overflow": 422,
    "/too-slow": 422,
    "/duplicate": 409,
    "/budget-exhausted": 429,
    "/content-refused": 422,
    "/upstream": 502,
}
"""What each answers with. Spelled out rather than read back from the table, so a changed
number shows up as a changed test rather than a changed handler."""

PASSED_THROUGH_PATHS = (
    "/storage-unavailable",
    "/concurrent-update",
    "/missing-grant",
    "/vendor-rejection",
)
"""What the use case lets through on purpose, to be answered `500`."""

LEAKS = ("10.0.0.5", "statement", "usage_records", "sk-ant")
"""Fragments of those failures' messages, none of which may reach a caller."""

_UNPUBLISHED: dict[str, Callable[[], Exception]] = {
    # llm-client addresses no resource by id; a stray `NotFoundError` is a defect.
    "/not-found": NotFoundError,
    "/usage-not-recorded": lambda: UsageNotRecordedError(
        input_tokens=120,
        output_tokens=30,
        provider="anthropic",
        model="claude-haiku-4-5",
        cause=StorageUnavailableError(),
    ),
    # What a value object or entity raises when an invariant no caller could have violated
    # is broken — `field` unset, so nothing upstream translated it.
    "/domain-invariant": lambda: DomainValidationError(INTERNAL_INVARIANT_MESSAGE),
    # The other half: the caller's to fix, but the use case did not translate it.
    "/untranslated-field-error": lambda: DomainValidationError(
        "Name must not be empty", field="name"
    ),
    "/storage-unavailable": lambda: StorageUnavailableError(
        "connection to server at 10.0.0.5 failed"
    ),
    "/concurrent-update": lambda: ConcurrentUpdateError(
        "canceling statement due to statement timeout"
    ),
    "/missing-grant": lambda: IntegrityError("permission denied for table usage_records"),
    "/vendor-rejection": lambda: ProviderRejectedRequestError(
        "invalid x-api-key sk-ant-1234", status=401
    ),
}


def _the(error: PlatformError) -> Callable[[], Exception]:
    return lambda: error


RAISED: dict[str, Callable[[], Exception]] = {
    **{path: _the(error) for path, error in PUBLISHED.items()},
    **_UNPUBLISHED,
}
"""Every route of the two tests: path -> what builds the exception raised there."""
