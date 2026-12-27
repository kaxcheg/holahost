"""The two declarations of one error contract must agree.

`application/exceptions` declares each error — its identity (class name) and its
`details` shape (`details_dict()`). `interface/http/error_schemas` declares the same
thing as Pydantic models, which is what puts it into `docs/openapi.json`. The layering
forbids merging them (the application layer must not depend on a serialization library),
so this file is what stops them drifting: rename an error class, add a `details` key, or
change one without the other, and one of these fails.

The platform's own errors come from `holahost-http` and their models from
`holahost-fastapi`, where the pairing is checked; what this file covers is the pairing
*this service* declares — including the
platform errors it publishes, since which of them appear in its schema is its decision.
"""

from __future__ import annotations

from typing import get_args

import pytest
from holahost_fastapi.error_schemas import (
    InvalidPayloadErrorBody,
    MalformedRequestErrorBody,
    NotFoundErrorBody,
)
from holahost_http import (
    InvalidPayloadError,
    MalformedRequestError,
    NotFoundError,
    PlatformError,
    error_envelope,
)
from pydantic import BaseModel

from application.exceptions import (
    UPLOAD_FAILURES,
    DocumentNotReadyError,
    DocumentParseError,
    EmptyDocumentError,
    IndexingAttemptsExhaustedError,
    IndexingTimedOutError,
    IndexingUnavailableError,
    ParsedTextTooLargeError,
    TooManyChunksError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from interface.fastapi.error_schemas import (
    UPLOAD_FAILURE_MODELS,
    DocumentNotReadyErrorBody,
    DocumentParseErrorBody,
    EmptyDocumentErrorBody,
    IndexingAttemptsExhaustedErrorBody,
    IndexingTimedOutErrorBody,
    IndexingUnavailableErrorBody,
    ParsedTextTooLargeErrorBody,
    TooManyChunksErrorBody,
    UnsupportedMediaTypeErrorBody,
    UploadTooLargeErrorBody,
)
from interface.http.errors import ERROR_CONTRACT

# One sample per published error, paired with the model that publishes it. Both `limit`
# cases of InvalidPayloadError are here because `None` is a published value, not an
# absent key.
_PUBLISHED: list[tuple[PlatformError, type[BaseModel]]] = [
    (UnsupportedMediaTypeError(allowed=("application/pdf",)), UnsupportedMediaTypeErrorBody),
    (InvalidPayloadError(field="name", limit=200), InvalidPayloadErrorBody),
    (InvalidPayloadError(field="query"), InvalidPayloadErrorBody),
    (MalformedRequestError(), MalformedRequestErrorBody),
    (UploadTooLargeError(limit=1, actual=2), UploadTooLargeErrorBody),
    (NotFoundError(), NotFoundErrorBody),
    (DocumentNotReadyError(status="pending"), DocumentNotReadyErrorBody),
    (IndexingUnavailableError(), IndexingUnavailableErrorBody),
]
"""Only the errors this service answers with. `401`/`503`, `429` and the transport `413`
come from the shared edge and are the platform's contract, identical behind every
service — this document does not restate them (see `error_schemas`)."""


# The second half of the contract: what an accepted upload can end `failed` with, published
# as the variants of the document's `failure` — the same identity and the same `details`
# whether it arrives in an error envelope or there.
_FAILURES: list[tuple[PlatformError, type[BaseModel]]] = [
    (DocumentParseError(), DocumentParseErrorBody),
    (EmptyDocumentError(min_chars=200), EmptyDocumentErrorBody),
    (ParsedTextTooLargeError(limit=1, actual=2), ParsedTextTooLargeErrorBody),
    (TooManyChunksError(limit=500, actual=501), TooManyChunksErrorBody),
    (IndexingTimedOutError(limit_seconds=600), IndexingTimedOutErrorBody),
    (IndexingAttemptsExhaustedError(attempts=3), IndexingAttemptsExhaustedErrorBody),
]


@pytest.mark.parametrize(
    ("error", "model"), _PUBLISHED + _FAILURES, ids=lambda x: getattr(x, "__name__", "")
)
class TestEachPublishedErrorMatchesItsModel:
    def test_the_published_half_of_the_envelope_validates(
        self, error: PlatformError, model: type[BaseModel]
    ) -> None:
        # `message` is dropped before validating, and that is the assertion: it rides the
        # wire for a person reading a log by hand and is deliberately in no model, so
        # `extra="forbid"` rejects it. Everything else must validate exactly — a `details`
        # key nobody published fails here rather than reaching a consumer that has no
        # schema for it.
        body = dict(error_envelope(error.code, str(error), error.details_dict())["error"])  # type: ignore[call-overload]
        assert body.pop("message")

        model.model_validate(body)

    def test_the_identity_matches(self, error: PlatformError, model: type[BaseModel]) -> None:
        # The anti-rename guard: `code` is derived from the class name, and the model
        # pins it as a Literal. Rename the class and this fails — which is the whole
        # point of deriving rather than declaring.
        published = model.model_fields["code"].annotation
        assert published is not None
        assert error.code in getattr(published, "__args__", ())


def test_every_error_in_the_contract_has_a_model() -> None:
    """`ERROR_CONTRACT` is what the handler will answer with; nothing in it may be
    missing from the published schema."""
    covered = {type(error) for error, _ in _PUBLISHED}
    assert set(ERROR_CONTRACT) <= covered


def test_every_failure_of_an_upload_has_a_model() -> None:
    """`UPLOAD_FAILURES` is what the worker may record; nothing in it may be missing from
    the published variants of `failure` — and nothing published may be outside it, but
    `InternalError`."""
    assert {type(error) for error, _ in _FAILURES} == set(UPLOAD_FAILURES)
    published = {
        get_args(model.model_fields["code"].annotation)[0] for model in UPLOAD_FAILURE_MODELS
    }
    assert published == {cls.__name__ for cls in UPLOAD_FAILURES} | {"InternalError"}
