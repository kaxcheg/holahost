"""What this service publishes, and the status each error answers with.

Two declarations and nothing else, which is the point: the machinery around them — the MRO
walk that answers an unpublished subclass as its published ancestor, the closed vocabulary
that turns everything else into `500 InternalError` with an empty body, the failure log —
belongs to every service equally and lives in `holahost_http`, with a binding to each web
stack. Both declarations are handed to both stacks as data, the same two objects: to
`holahost_fastapi.create_edge_app` by `interface/fastapi/app.py` and to
`holahost_django.service_settings` by `interface/django/app.py`.

`MalformedRequestError` has no row here despite being an error this service answers with:
`RequestIdMiddleware` produces it before routing, so its status is an argument where the
edge is assembled, and a row would be a second source for the same number.

Neither has the refusals of an accepted upload (`application.exceptions.UPLOAD_FAILURES`):
the worker finds them after the response, and they arrive in the document's `failure`.

`docs/openapi.json` publishes this table: `interface/fastapi/error_schemas.py` states it as
the response models that document is written from, and CI diffs any change.
"""

from __future__ import annotations

from holahost_http import ErrorContract, InvalidPayloadError, NotFoundError

from application.exceptions import (
    DocumentNotReadyError,
    IndexingUnavailableError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from domain.exceptions import DomainValidationError

ERROR_CONTRACT: ErrorContract = {
    UnsupportedMediaTypeError: 415,
    InvalidPayloadError: 422,
    UploadTooLargeError: 413,
    NotFoundError: 404,
    DocumentNotReadyError: 409,
    IndexingUnavailableError: 503,
}
"""`InvalidPayloadError` is 422 rather than 400: by RFC 9110 §15.5.1 a 400 is broken
syntax or framing, while 422 (RFC 4918 §11.2) is a syntactically correct request whose
content could not be processed. 400 is used by no mapping here — it stays reserved for an
HTTP framing violation, which this service does not produce."""

SILENT_500_TYPES: tuple[type[Exception], ...] = (DomainValidationError,)
"""Answered `500` with an empty body, through an ordinary handler.

A domain invariant that reached the interface layer untranslated is a defect either way:
an unset `field` is internal by definition, and a `field`-carrying one means the use case
owing it a published error did not produce one. Named rather than left to each framework's
handling of an exception nobody mapped, which under either stack ends in an unstructured
traceback outside the JSON log and outside its scrubbing — FastAPI's bare-`Exception`
handler re-raises after writing the response, Django logs the traceback itself."""
