"""This service's half of the exception -> envelope mapping, as the FastAPI stack serves it.
Its peer is `tests/unit/interface/django/test_errors.py`, and the cases are the same:
`tests/_support/errors.py` declares them once.

The machinery is `holahost_fastapi.register_error_handlers`' and is tested there: the MRO
walk, the closed vocabulary, the bare-`Exception` path and its header echo, the log level
following the status. What is left here is what this service decides — which errors it
publishes and with what status, and that its own untranslated domain-invariant violation,
and the storage failures it passes through on purpose, are answered `500` rather than
reaching Starlette's re-raising handler.

The table itself is no stack's: `tests/unit/interface/http/test_errors.py` holds it to the
same statuses with no framework in sight, and the integration suite holds both stacks to
the same answers.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from holahost_http import RequestIdMiddleware
from tests._support.errors import (
    INTERNAL_INVARIANT_MESSAGE,
    LEAKS,
    PASSED_THROUGH_PATHS,
    PUBLISHED,
    PUBLISHED_STATUSES,
    RAISED,
)
from tests._support.fastapi import register_test_handlers

from config.logging import configure_logging
from interface.http.errors import ERROR_CONTRACT


def _raising(make: Callable[[], Exception]) -> Callable[[], None]:
    def route() -> None:
        raise make()

    return route


def _last_event(captured: str) -> dict[str, Any]:
    event: dict[str, Any] = json.loads(captured.strip().splitlines()[-1])
    return event


def _build_app() -> FastAPI:
    # The service's fields declared, as the entry point does: an error reporting a field outside the
    # allowlist fails in its own handler.
    configure_logging()
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    register_test_handlers(app)
    for path, make in RAISED.items():
        app.add_api_route(path, _raising(make))
    return app


def _client() -> TestClient:
    # `raise_server_exceptions` stays on, and that is what pins the registration: a type
    # missing from `SILENT_500_TYPES` still gets the same `500` envelope and log line from the
    # bare-`Exception` handler, which then re-raises — the traceback outside the JSON log. With
    # the flag off the re-raise is swallowed and a missing registration passes every check.
    return TestClient(_build_app())


class TestTheContract:
    @pytest.mark.parametrize(("path", "status"), list(PUBLISHED_STATUSES.items()))
    def test_every_published_error_answers_its_declared_status(
        self, path: str, status: int
    ) -> None:
        error = PUBLISHED[path]

        response = _client().get(path)

        assert ERROR_CONTRACT[type(error)] == status
        assert response.status_code == status
        assert response.json()["error"]["code"] == error.code

    def test_the_platform_s_not_found_is_not_this_service_s_to_publish(self) -> None:
        # llm-client addresses no resource by id; a stray `NotFoundError` is a defect.
        assert _client().get("/not-found").status_code == 500

    def test_a_budget_refusal_says_when_to_come_back(self) -> None:
        response = _client().get("/budget-exhausted")

        # Two hours ahead when the cases were imported; the suite's own run time comes off it.
        assert 6000 < int(response.headers["Retry-After"]) <= 7200

    def test_the_rate_limit_style_header_is_on_no_other_refusal(self) -> None:
        assert "Retry-After" not in _client().get("/upstream").headers


class TestTheCompletionEventOfARefusal:
    def test_an_upstream_failure_reports_its_attempts_and_timeouts(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_logging()

        _client().get("/upstream")

        event = _last_event(capsys.readouterr().out)
        assert (event["outcome"], event["attempts"], event["provider_timeouts"]) == (
            "UpstreamLlmError",
            2,
            2,
        )

    def test_an_unrecorded_spend_still_reaches_the_event(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_logging()

        response = _client().get("/usage-not-recorded")

        event = _last_event(capsys.readouterr().out)
        assert response.status_code == 500
        assert event["outcome"] == "InternalError"
        assert (event["input_tokens"], event["output_tokens"]) == (120, 30)
        assert (event["provider"], event["model"]) == ("anthropic", "claude-haiku-4-5")


class TestDomainValidationErrorIsInternal:
    """The `SILENT_500_TYPES` wiring. Both halves are a defect: an unset `field` is internal by
    definition, and a `field`-carrying one that got this far means the use case owing it a
    published error did not produce one."""

    def test_an_invariant_violation_is_500_without_leaking(self) -> None:
        response = _client().get("/domain-invariant")

        assert response.status_code == 500
        assert response.json()["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }
        assert "total=" not in response.text

    def test_the_reason_reaches_the_log(self, capsys: pytest.CaptureFixture[str]) -> None:
        # The body carries nothing, so this line is the only place the cause survives.
        configure_logging()

        _client().get("/domain-invariant")

        assert INTERNAL_INVARIANT_MESSAGE in capsys.readouterr().out

    def test_an_untranslated_field_error_is_also_500_not_a_guessed_4xx(self) -> None:
        response = _client().get("/untranslated-field-error")

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}


class TestPassedThroughFailuresAreInternal:
    """What the use case lets through on purpose, to be answered `500`: a budget read's storage
    failure — retrying within the request is pointless, and generating without the check would
    be unaccounted spend — and every candidate's vendor rejecting the request, which is this
    service's own defect."""

    @pytest.mark.parametrize("path", PASSED_THROUGH_PATHS)
    def test_is_500_without_leaking(self, path: str) -> None:
        response = _client().get(path)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"
        for fragment in LEAKS:
            assert fragment not in response.text
