"""What this service publishes, and the status each error answers with.

Two declarations and nothing else, which is the point: the machinery around them — the MRO
walk that answers an unpublished subclass as its published ancestor, the closed vocabulary
that turns everything else into `500 InternalError` with an empty body, the failure log —
belongs to every service equally and lives in `holahost_http`, with a binding to each web
stack. Both declarations are handed to both stacks as data, the same two objects: to
`holahost_fastapi.create_edge_app` by `interface/fastapi/app.py` and to
`holahost_django.service_settings` by `interface/django/app.py`.

An error the edge answers with before routing has no row here: its status is an argument
where the edge is assembled, and a row would be a second source for the same number.

`docs/openapi.json` publishes this table: `interface/fastapi/error_schemas.py` states it as
the response models that document is written from, and CI diffs any change.
"""

from __future__ import annotations

from holahost_http import ErrorContract, InvalidPayloadError, NotFoundError

from domain.exceptions import DomainValidationError

ERROR_CONTRACT: ErrorContract = {
    # `InvalidPayloadError` is required: it is what a framework's own request validation
    # is answered with, and both stacks' bindings refuse a contract without it.
    InvalidPayloadError: 422,
    NotFoundError: 404,
}
"""422 rather than 400 for a rejected field: by RFC 9110 §15.5.1 a 400 is broken syntax or
framing, while 422 (RFC 4918 §11.2) is a syntactically correct request whose content could
not be processed. Reserve 400 for an HTTP framing violation."""

SILENT_500_TYPES: tuple[type[Exception], ...] = (DomainValidationError,)
"""Answered `500` with an empty body, through an ordinary handler.

A domain invariant that reached the interface layer untranslated is a defect either way: an
unset `field` is internal by definition, and a `field`-carrying one means the use case owing
it a published error did not produce one. Named rather than left to each framework's
handling of an exception nobody mapped, which under either stack ends in an unstructured
traceback outside the JSON log and outside its scrubbing — FastAPI's bare-`Exception`
handler re-raises after writing the response, Django logs the traceback itself. Another
type joins only for the same reason: it must never reach a caller, and its reason must
still reach the log."""
