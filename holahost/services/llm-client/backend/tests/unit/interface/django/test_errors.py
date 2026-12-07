"""This service's half of the exception -> envelope mapping, as the Django stack serves it.
Its peer is `tests/unit/interface/fastapi/test_errors.py`, and the cases are the same:
`tests/_support/errors.py` declares them once.

The machinery is `holahost_django.error_handlers`' and is tested there: which of DRF's and
Django's own exceptions is which answer, the closed vocabulary, the log level following the
status. What is left here is what this service decides — which errors it publishes and with
what status, and that its own untranslated domain-invariant violation, and the storage
failures it passes through on purpose, are answered `500` by the handler rather than left
to Django, which would log a traceback of its own.

The table itself is no stack's: `tests/unit/interface/http/test_errors.py` holds it to the
same statuses with no framework in sight, and the integration suite holds both stacks to
the same answers.

Nothing of Django is imported at the top of this module: `build_views_app` sets it up first.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from holahost_auth import TokenContext
from holahost_http.testing import AsgiClient
from tests._support.builders import CLIENT
from tests._support.django import build_views_app
from tests._support.errors import (
    INTERNAL_INVARIANT_MESSAGE,
    LEAKS,
    PASSED_THROUGH_PATHS,
    PUBLISHED,
    PUBLISHED_STATUSES,
)

from config.logging import configure_logging
from interface.http.errors import ERROR_CONTRACT

_ROUTES = "tests.unit.interface.django.error_routes"
_TOKEN = TokenContext(subject=CLIENT, client_id=CLIENT, roles=(), act=None)
_HEADERS = {"X-Request-ID": "test-request-id"}


@pytest.fixture
def client() -> Iterator[AsgiClient]:
    """The service's own Django settings — its error contract among them — serving routes
    that raise instead of the service's."""
    # The service's fields declared, as the entry point does: an error reporting a field
    # outside the allowlist fails in its own handler.
    configure_logging()
    app = build_views_app(_TOKEN)
    # After `build_views_app`: Django's test tooling reads its settings as it loads.
    from django.test.utils import override_settings

    with override_settings(ROOT_URLCONF=_ROUTES):
        yield AsgiClient(app, raise_app_exceptions=False, headers=_HEADERS)


def _last_event(captured: str) -> dict[str, Any]:
    lines = [json.loads(line) for line in captured.strip().splitlines() if line.startswith("{")]
    events: list[dict[str, Any]] = [line for line in lines if line.get("event") == "op_completed"]
    return events[-1]


def _tracebacks_django_logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What pins the registration: a type missing from `SILENT_500_TYPES` is re-raised by the
    handler, and Django then reports the exception itself, on this logger, with its message
    and traceback — outside the completion event and its allowlist."""
    return [
        record for record in caplog.records if record.name == "django.request" and record.exc_info
    ]


class TestTheContract:
    @pytest.mark.parametrize(("path", "status"), list(PUBLISHED_STATUSES.items()))
    def test_every_published_error_answers_its_declared_status(
        self, client: AsgiClient, path: str, status: int
    ) -> None:
        error = PUBLISHED[path]

        response = client.get(path)

        assert ERROR_CONTRACT[type(error)] == status
        assert response.status_code == status
        assert response.json()["error"]["code"] == error.code

    def test_the_platform_s_not_found_is_not_this_service_s_to_publish(
        self, client: AsgiClient
    ) -> None:
        # llm-client addresses no resource by id; a stray `NotFoundError` is a defect.
        assert client.get("/not-found").status_code == 500

    def test_a_budget_refusal_says_when_to_come_back(self, client: AsgiClient) -> None:
        response = client.get("/budget-exhausted")

        # Two hours ahead when the cases were imported; the suite's own run time comes off it.
        assert 6000 < int(response.headers["Retry-After"]) <= 7200

    def test_the_rate_limit_style_header_is_on_no_other_refusal(self, client: AsgiClient) -> None:
        assert "Retry-After" not in client.get("/upstream").headers


class TestTheCompletionEventOfARefusal:
    def test_an_upstream_failure_reports_its_attempts_and_timeouts(
        self, client: AsgiClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Again, now that `capsys` is in place: the logger writes to the stream it was
        # configured on.
        configure_logging()

        client.get("/upstream")

        event = _last_event(capsys.readouterr().out)
        assert (event["outcome"], event["attempts"], event["provider_timeouts"]) == (
            "UpstreamLlmError",
            2,
            2,
        )

    def test_an_unrecorded_spend_still_reaches_the_event(
        self, client: AsgiClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_logging()

        response = client.get("/usage-not-recorded")

        event = _last_event(capsys.readouterr().out)
        assert response.status_code == 500
        assert event["outcome"] == "InternalError"
        assert (event["input_tokens"], event["output_tokens"]) == (120, 30)
        assert (event["provider"], event["model"]) == ("anthropic", "claude-haiku-4-5")


class TestDomainValidationErrorIsInternal:
    """The `SILENT_500_TYPES` wiring. Both halves are a defect: an unset `field` is internal by
    definition, and a `field`-carrying one that got this far means the use case owing it a
    published error did not produce one."""

    def test_an_invariant_violation_is_500_without_leaking(self, client: AsgiClient) -> None:
        response = client.get("/domain-invariant")

        assert response.status_code == 500
        assert response.json()["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }
        assert "total=" not in response.text

    def test_the_reason_reaches_the_log(
        self, client: AsgiClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The body carries nothing, so this line is the only place the cause survives.
        configure_logging()

        client.get("/domain-invariant")

        assert INTERNAL_INVARIANT_MESSAGE in capsys.readouterr().out

    def test_django_logs_no_traceback_of_its_own(
        self, client: AsgiClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="django.request"):
            client.get("/domain-invariant")

        assert _tracebacks_django_logged(caplog) == []

    def test_an_untranslated_field_error_is_also_500_not_a_guessed_4xx(
        self, client: AsgiClient
    ) -> None:
        response = client.get("/untranslated-field-error")

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}


class TestPassedThroughFailuresAreInternal:
    """What the use case lets through on purpose, to be answered `500`: a budget read's storage
    failure — retrying within the request is pointless, and generating without the check would
    be unaccounted spend — and every candidate's vendor rejecting the request, which is this
    service's own defect."""

    @pytest.mark.parametrize("path", PASSED_THROUGH_PATHS)
    def test_is_500_without_leaking(
        self, client: AsgiClient, caplog: pytest.LogCaptureFixture, path: str
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="django.request"):
            response = client.get(path)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"
        for fragment in LEAKS:
            assert fragment not in response.text
        assert _tracebacks_django_logged(caplog) == []
