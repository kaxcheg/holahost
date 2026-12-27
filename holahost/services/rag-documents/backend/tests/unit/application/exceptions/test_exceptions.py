"""Tests for the application-layer, HTTP-facing exception hierarchy.

Every `code` asserted below is the class's own name, and that is the whole point: the
value a consumer branches on, and the value an operator reads out of a log, greps back to
the class that produced it in one step. These assertions are what makes a rename fail
loudly — it is a change to the wire contract, not a refactor.

`InvalidPayloadError`, `MalformedRequestError` and `NotFoundError` are absent: they are
the platform's, defined and tested in `holahost-http`. That this service publishes them
is asserted where that decision lives — `test_error_schemas.py`.
"""

from __future__ import annotations

from application.exceptions import (
    UPLOAD_FAILURES,
    ApplicationError,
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


class TestApplicationError:
    def test_the_base_is_not_a_published_error(self) -> None:
        # It has an identity like everything else, but nothing publishes it: the base is
        # absent from `ERROR_CONTRACT`, so the handler answers an instance of it with the
        # out-of-contract `InternalError` and never emits this value.
        error = ApplicationError("boom")
        assert error.code == "ApplicationError"
        assert error.details_dict() == {}


class TestUnsupportedMediaTypeError:
    def test_wire_shape(self) -> None:
        error = UnsupportedMediaTypeError(allowed=("application/pdf", "text/plain"))
        assert error.code == "UnsupportedMediaTypeError"
        assert error.details_dict() == {"allowed": ["application/pdf", "text/plain"]}


class TestUploadTooLargeError:
    def test_wire_shape(self) -> None:
        error = UploadTooLargeError(limit=8_388_608, actual=9_000_000)
        assert error.code == "UploadTooLargeError"
        assert error.details_dict() == {"limit": 8_388_608, "actual": 9_000_000}


class TestParsedTextTooLargeError:
    def test_wire_shape(self) -> None:
        error = ParsedTextTooLargeError(limit=200_000, actual=250_000)
        assert error.code == "ParsedTextTooLargeError"
        assert error.details_dict() == {"limit": 200_000, "actual": 250_000}

    def test_does_not_share_an_identity_with_upload_too_large(self) -> None:
        # Two errors, two identities: sharing one would leave the status as the only
        # thing telling a caller which limit it hit.
        assert (
            UploadTooLargeError(limit=1, actual=2).code
            != ParsedTextTooLargeError(limit=1, actual=2).code
        )


class TestEmptyDocumentError:
    def test_wire_shape(self) -> None:
        error = EmptyDocumentError(min_chars=200)
        assert error.code == "EmptyDocumentError"
        assert error.details_dict() == {"min_chars": 200}


class TestDocumentParseError:
    def test_has_its_own_identity_and_no_details(self) -> None:
        # Shared `InvalidPayloadError`'s code with `{"field": "file"}` once, so a caller had
        # to read a `details` value to tell "your file is corrupt" from "your name is
        # too long".
        error = DocumentParseError()
        assert error.code == "DocumentParseError"
        assert error.details_dict() == {}


class TestTooManyChunksError:
    def test_wire_shape(self) -> None:
        error = TooManyChunksError(limit=500, actual=501)
        assert error.code == "TooManyChunksError"
        assert error.details_dict() == {"limit": 500, "actual": 501}


class TestDocumentNotReadyError:
    def test_wire_shape(self) -> None:
        # The status is what tells "come back later" (pending) from "replace it" (failed).
        error = DocumentNotReadyError(status="pending")
        assert error.code == "DocumentNotReadyError"
        assert error.details_dict() == {"status": "pending"}


class TestIndexingUnavailableError:
    def test_has_its_own_identity_and_no_details(self) -> None:
        error = IndexingUnavailableError()
        assert error.code == "IndexingUnavailableError"
        assert error.details_dict() == {}


class TestIndexingTimedOutError:
    def test_wire_shape(self) -> None:
        error = IndexingTimedOutError(limit_seconds=600)
        assert error.code == "IndexingTimedOutError"
        assert error.details_dict() == {"limit_seconds": 600}


class TestIndexingAttemptsExhaustedError:
    def test_wire_shape(self) -> None:
        error = IndexingAttemptsExhaustedError(attempts=3)
        assert error.code == "IndexingAttemptsExhaustedError"
        assert error.details_dict() == {"attempts": 3}


class TestTheFailuresOfAnUpload:
    def test_are_the_pipeline_s_refusals_and_the_two_the_worker_raises_itself(self) -> None:
        # A closed list, like the HTTP contract: whatever else ends a run is recorded as
        # `InternalError`, and its reason goes to the log alone.
        assert set(UPLOAD_FAILURES) == {
            DocumentParseError,
            EmptyDocumentError,
            ParsedTextTooLargeError,
            TooManyChunksError,
            IndexingTimedOutError,
            IndexingAttemptsExhaustedError,
        }
