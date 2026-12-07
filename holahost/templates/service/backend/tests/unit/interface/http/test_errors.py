"""This service's error contract, with no web framework in sight.

`ERROR_CONTRACT` and `SILENT_500_TYPES` are handed to both stacks as data, and what an error
is answered with is decided by `holahost_http.ErrorAnswers` before either framework shapes a
response. So the table can be held to its statuses here, once, for both: each stack's own
suite then only has to show that its binding asks the same question
(`tests/unit/interface/fastapi/test_errors.py`, `tests/unit/interface/django/test_errors.py`).
"""

from __future__ import annotations

import pytest
from holahost_http import ErrorAnswers, InvalidPayloadError, NotFoundError, PlatformError, Scope

from config.logging import configure_logging
from domain.exceptions import DomainValidationError
from interface.http.api_base import API_BASE_URL
from interface.http.errors import ERROR_CONTRACT, SILENT_500_TYPES

_PUBLISHED: list[tuple[PlatformError, int]] = [
    (InvalidPayloadError(field="name"), 422),
    (NotFoundError(), 404),
]


def _scope() -> Scope:
    return {"type": "http", "method": "GET", "path": f"{API_BASE_URL}/things", "state": {}}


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
        # A row added without a line above would be published and never pinned.
        assert {type(error) for error, _ in _PUBLISHED} == set(ERROR_CONTRACT)

    def test_an_error_this_service_never_published_is_internal(self, answers: ErrorAnswers) -> None:
        class Unpublished(PlatformError):
            pass

        answer = answers.platform_error(_scope(), Unpublished("total=-3"))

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

    def test_none_of_them_is_published(self) -> None:
        # Published and silent at once would be two answers for one exception.
        assert not set(SILENT_500_TYPES) & set(ERROR_CONTRACT)
