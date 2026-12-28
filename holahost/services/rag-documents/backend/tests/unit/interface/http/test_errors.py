"""This service's error contract, with no web framework in sight.

`ERROR_CONTRACT` and `SILENT_500_TYPES` are handed to both stacks as data, and what an error
is answered with is decided by `holahost_http.ErrorAnswers` before either framework shapes a
response. So the table can be held to its statuses here, once, for both: each stack's own
suite then only has to show that its binding asks the same question
(`tests/unit/interface/fastapi/test_errors.py`, `tests/unit/interface/django/test_views.py`).
"""

from __future__ import annotations

import pytest
from holahost_http import ErrorAnswers, InvalidPayloadError, NotFoundError, PlatformError, Scope

from application.exceptions import (
    UPLOAD_FAILURES,
    ApplicationError,
    DocumentNotReadyError,
    IndexingUnavailableError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from config.logging import configure_logging
from domain.exceptions import ChunkCountExceededError, DomainValidationError
from interface.http.errors import ERROR_CONTRACT, SILENT_500_TYPES

_STATUSES: dict[type[PlatformError], int] = {
    UnsupportedMediaTypeError: 415,
    InvalidPayloadError: 422,
    UploadTooLargeError: 413,
    NotFoundError: 404,
    DocumentNotReadyError: 409,
    IndexingUnavailableError: 503,
}


def _scope() -> Scope:
    return {"type": "http", "method": "POST", "path": "/api/rag-documents/documents", "state": {}}


@pytest.fixture
def answers() -> ErrorAnswers:
    # The service's fields declared, as an entry point does: an error reporting a field
    # outside the allowlist fails while its answer is being built.
    configure_logging()
    return ErrorAnswers(ERROR_CONTRACT)


class TestTheContract:
    def test_every_published_error_is_held_to_its_status(self) -> None:
        """Spelled out rather than read back from the table, so a changed number — or a row
        added or dropped — shows up as a changed test rather than a changed handler."""
        assert dict(ERROR_CONTRACT) == _STATUSES

    def test_a_published_error_answers_as_itself_with_its_details(
        self, answers: ErrorAnswers
    ) -> None:
        answer = answers.platform_error(_scope(), UploadTooLargeError(limit=100, actual=200))

        assert answer.status == 413
        assert answer.content["error"] == {
            "code": "UploadTooLargeError",
            "message": str(UploadTooLargeError(limit=100, actual=200)),
            "details": {"limit": 100, "actual": 200},
        }

    def test_two_errors_may_share_a_status_and_stay_distinguishable(self) -> None:
        # `UnsupportedMediaTypeError` and `InvalidPayloadError` both refuse an upload; the
        # identity, not the status, is what a consumer branches on.
        assert ERROR_CONTRACT[InvalidPayloadError] == 422
        assert UnsupportedMediaTypeError(allowed=()).code != InvalidPayloadError("name").code

    def test_no_failure_of_an_upload_is_answered_by_a_request(self) -> None:
        # The worker finds them, after the response: they arrive in the document's
        # `failure`, never as a status.
        assert not set(UPLOAD_FAILURES) & set(ERROR_CONTRACT)

    def test_an_error_this_service_never_published_is_internal(self, answers: ErrorAnswers) -> None:
        class Unpublished(ApplicationError):
            pass

        answer = answers.platform_error(_scope(), Unpublished("norm=0.9993"))

        # A 500 body carries no internal detail; the reason goes to the log.
        assert answer.status == 500
        assert answer.content["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }


class TestWhatIsAnsweredInternalWithoutATraceback:
    """`SILENT_500_TYPES`: a domain invariant that reached the interface untranslated. Both
    halves are a defect — an unset `field` is internal by definition, and a `field`-carrying
    one means the use case owing it a published error did not produce one — and both stacks
    answer it `500` with the cause in the completion event alone."""

    def test_the_domain_s_invariant_violation_is_named(self) -> None:
        assert DomainValidationError in SILENT_500_TYPES

    def test_naming_the_base_covers_what_a_use_case_should_have_translated(self) -> None:
        # The subclass a use case is supposed to catch and turn into `TooManyChunksError`.
        assert issubclass(ChunkCountExceededError, SILENT_500_TYPES)

    def test_none_of_them_is_published(self) -> None:
        # Published and silent at once would be two answers for one exception.
        assert not set(SILENT_500_TYPES) & set(ERROR_CONTRACT)
