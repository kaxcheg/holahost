"""This service's error contract, with no web framework in sight.

`ERROR_CONTRACT` and `SILENT_500_TYPES` are handed to both stacks as data, and what an error
is answered with is decided by `holahost_http.ErrorAnswers` before either framework shapes a
response. So the table can be held to its statuses here, once, for both: each stack's own
suite then only has to show that its binding asks the same question
(`tests/unit/interface/fastapi/test_errors.py`, `tests/unit/interface/django/test_errors.py`),
and it does so with the same errors — `tests/_support/errors.py`.
"""

from __future__ import annotations

import pytest
from holahost_http import ErrorAnswers, NotFoundError, PlatformError, Scope
from tests._support.errors import PUBLISHED, PUBLISHED_STATUSES

from application.exceptions import UsageNotRecordedError
from application.ports.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    ProviderRejectedRequestError,
    StorageUnavailableError,
)
from config.logging import SERVICE_LOG_FIELDS, configure_logging
from domain.exceptions import DomainValidationError
from interface.http.errors import ERROR_CONTRACT, SILENT_500_TYPES

_PUBLISHED: list[tuple[PlatformError, int]] = [
    (error, PUBLISHED_STATUSES[path]) for path, error in PUBLISHED.items()
]


def _scope() -> Scope:
    return {"type": "http", "method": "POST", "path": "/api/llm-client/generate", "state": {}}


@pytest.fixture
def answers() -> ErrorAnswers:
    # The service's fields declared, as an entry point does: an error reporting a field
    # outside the allowlist fails while its answer is being built.
    configure_logging()
    return ErrorAnswers(ERROR_CONTRACT)


class TestTheContract:
    @pytest.mark.parametrize(
        ("error", "status"), _PUBLISHED, ids=lambda value: type(value).__name__
    )
    def test_every_published_error_answers_its_declared_status(
        self, answers: ErrorAnswers, error: PlatformError, status: int
    ) -> None:
        """Spelled out rather than read back from the table, so a changed number shows up as
        a changed test rather than a changed handler."""
        answer = answers.platform_error(_scope(), error)

        assert answer.status == status
        assert answer.content["error"]["code"] == error.code  # type: ignore[index]

    def test_every_row_of_the_table_is_held_to_a_status_here(self) -> None:
        # A row added without a case in `tests/_support/errors.py` would be published and
        # never pinned — here or in either stack's suite.
        assert {type(error) for error, _ in _PUBLISHED} == set(ERROR_CONTRACT)

    def test_the_platform_s_not_found_is_not_this_service_s_to_publish(
        self, answers: ErrorAnswers
    ) -> None:
        # llm-client addresses no resource by id; a stray `NotFoundError` is a defect.
        assert answers.platform_error(_scope(), NotFoundError()).status == 500

    def test_a_budget_refusal_says_when_to_come_back(self, answers: ErrorAnswers) -> None:
        headers = answers.platform_error(_scope(), PUBLISHED["/budget-exhausted"]).headers

        # Two hours ahead when the cases were imported; the suite's own run time comes off it.
        assert headers is not None
        assert 6000 < int(headers["Retry-After"]) <= 7200


class TestTheCompletionEventOfARefusal:
    @pytest.mark.parametrize("error", list(PUBLISHED.values()), ids=lambda e: type(e).__name__)
    def test_every_field_an_error_reports_is_declared(self, error: PlatformError) -> None:
        # Outside the allowlist, `log_event` raises while the refusal is being answered, and
        # the refusal the error stands for turns into a traceback — under either stack.
        assert set(error.log_fields()) <= SERVICE_LOG_FIELDS

    def test_the_unpublished_error_s_fields_are_declared_too(self) -> None:
        error = UsageNotRecordedError(
            input_tokens=1, output_tokens=1, provider="p", model="m", cause=IntegrityError()
        )
        assert set(error.log_fields()) <= SERVICE_LOG_FIELDS


class TestWhatIsAnsweredInternalWithoutATraceback:
    """`SILENT_500_TYPES`: what the use case lets through on purpose — a domain invariant
    nothing translated, a storage failure, every candidate's vendor rejecting the request —
    and both stacks answer `500` with the cause in the completion event alone."""

    @pytest.mark.parametrize(
        "silent",
        [
            DomainValidationError,
            StorageUnavailableError,
            ConcurrentUpdateError,
            IntegrityError,
            ProviderRejectedRequestError,
        ],
    )
    def test_the_type_is_named(self, silent: type[Exception]) -> None:
        assert silent in SILENT_500_TYPES

    def test_none_of_them_is_published(self) -> None:
        # Published and silent at once would be two answers for one exception.
        assert not set(SILENT_500_TYPES) & set(ERROR_CONTRACT)
