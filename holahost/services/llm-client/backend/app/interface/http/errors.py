"""What this service publishes, and the status each error answers with.

Two declarations and nothing else, which is the point: the machinery around them — the MRO
walk that answers an unpublished subclass as its published ancestor, the closed vocabulary
that turns everything else into `500 InternalError` with empty `details`, the failure log with
the fields an error carries, the headers it owes — belongs to every service equally and lives
in `holahost_http`, with a binding to each web stack. Both declarations are handed to both
stacks as data, the same two objects: to `holahost_fastapi.create_edge_app` by
`interface/fastapi/app.py` and to `holahost_django.service_settings` by
`interface/django/app.py`.

An error the middleware answers with before routing has no row here: its status is an
argument where the edge is assembled, and a row would be a second source for the same number.

`docs/openapi.json` publishes this table: `interface/fastapi/error_schemas.py` states it as
the response models that document is written from, and CI diffs any change.
"""

from __future__ import annotations

from holahost_http import ErrorContract, InvalidPayloadError

from application.exceptions import (
    BudgetExhaustedError,
    ContentRefusedError,
    ContextOverflowError,
    DuplicateRequestError,
    RequestTooSlowForSyncError,
    UnknownModelError,
    UpstreamLlmError,
)
from application.ports.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    ProviderRejectedRequestError,
    StorageUnavailableError,
)
from domain.exceptions import DomainValidationError

ERROR_CONTRACT: ErrorContract = {
    # `InvalidPayloadError` is required: it is what the framework's own request validation
    # is answered with, and `create_edge_app` refuses a contract without it.
    InvalidPayloadError: 422,
    UnknownModelError: 400,
    ContextOverflowError: 422,
    RequestTooSlowForSyncError: 422,
    DuplicateRequestError: 409,
    BudgetExhaustedError: 429,
    # 422, not 502: the vendor answered, and what could not be processed is the caller's content.
    ContentRefusedError: 422,
    UpstreamLlmError: 502,
}
"""422 rather than 400 for a rejected field: by RFC 9110 §15.5.1 a 400 is broken syntax or
framing, while 422 (RFC 4918 §11.2) is a syntactically correct request whose content could
not be processed. `UnknownModelError` holds 400 legitimately: it is not the request's form but a
reference inside it to nothing.

`UsageNotRecordedError` is absent on purpose — a paid answer whose record failed is this
service's defect, answered `500`; the spend it carries still reaches the completion event."""

SILENT_500_TYPES: tuple[type[Exception], ...] = (
    DomainValidationError,
    StorageUnavailableError,
    ConcurrentUpdateError,
    IntegrityError,
    ProviderRejectedRequestError,
)
"""Answered `500` with empty `details`, through an ordinary handler.

A domain invariant that reached the interface layer untranslated is a defect either way: an
unset `field` is internal by definition, and a `field`-carrying one means the use case owing
it a published error did not produce one. Named rather than left to the bare-`Exception`
handler, which Starlette binds to `ServerErrorMiddleware` — that one re-raises after writing
the response, so uvicorn prints an unstructured traceback outside the JSON log and outside
its scrubbing. Another type joins only for the same reason: it must never reach a caller,
and its reason must still reach the log. The use case lets four such through on purpose: the
storage failures of a budget read, whose driver message may name the host or the table, and every
candidate's vendor rejecting the request, whose message is the vendor's."""
