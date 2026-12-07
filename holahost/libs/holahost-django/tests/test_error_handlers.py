"""The exception -> envelope mapping and the caller, through a service-shaped Django app.

The assertions are the ones `holahost-fastapi` makes of its handlers, on purpose: a service
serves one contract from both stacks, so the two bindings have to answer the same request
the same way. What belongs to a service arrives as its contract; everything asserted here
is the machinery around it.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from tests.support import HEADERS, INTERNAL_DETAIL, client


def _last_event(captured: str) -> dict[str, Any]:
    lines = [line for line in captured.strip().splitlines() if line.startswith("{")]
    event: dict[str, Any] = json.loads(lines[-1])
    return event


class TestTheContractDecidesTheAnswer:
    def test_a_published_error_answers_with_its_status_identity_and_details(self) -> None:
        response = client().get("/api/svc/too-large", headers=HEADERS)

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "TooLargeError"
        assert response.json()["error"]["details"] == {"limit": 100, "actual": 200}

    def test_an_unpublished_subclass_is_answered_as_its_published_ancestor(self) -> None:
        response = client().get("/api/svc/derived-not-found", headers=HEADERS)

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NotFoundError"

    def test_an_error_outside_the_contract_is_internal_and_says_nothing(self) -> None:
        response = client().get("/api/svc/unpublished", headers=HEADERS)

        assert response.status_code == 500
        assert response.json()["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }
        assert "norm=" not in response.text

    def test_a_published_error_carries_the_headers_it_owes(self) -> None:
        response = client().get("/api/svc/retry-later", headers=HEADERS)

        assert response.status_code == 429
        assert response.headers["Retry-After"] == "42"


class TestSilent500Types:
    def test_the_body_leaks_nothing(self) -> None:
        response = client().get("/api/svc/domain-invariant", headers=HEADERS)

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}
        assert "norm=" not in response.text

    def test_the_cause_reaches_the_log_through_the_completion_event_alone(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        client().get("/api/svc/domain-invariant", headers=HEADERS)

        captured = capsys.readouterr()
        assert _last_event(captured.out)["error_reason"] == INTERNAL_DETAIL
        # No traceback: that is the whole of what naming the type buys.
        assert "Traceback" not in captured.err


class TestFrameworkValidation:
    def test_a_rejected_body_answers_the_platform_error(self) -> None:
        response = client().post("/api/svc/validated", json={}, headers=HEADERS)

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "InvalidPayloadError"
        assert response.json()["error"]["details"] == {"field": "x", "limit": None}

    def test_a_body_that_is_not_json_names_the_body(self) -> None:
        response = client().post(
            "/api/svc/validated",
            content=b"{not json",
            headers={**HEADERS, "Content-Type": "application/json"},
        )

        assert response.status_code == 422
        assert response.json()["error"]["details"]["field"] == "body"

    def test_a_body_of_the_wrong_media_type_names_the_body(self) -> None:
        response = client().post(
            "/api/svc/validated",
            content=b"x=1",
            headers={**HEADERS, "Content-Type": "text/plain"},
        )

        assert response.status_code == 422
        assert response.json()["error"]["details"]["field"] == "body"

    def test_a_body_that_is_not_an_object_names_the_body(self) -> None:
        response = client().post("/api/svc/validated", json=[1, 2], headers=HEADERS)

        assert response.status_code == 422
        assert response.json()["error"]["details"]["field"] == "body"


class TestUnexpectedExceptions:
    def test_a_bare_exception_leaks_nothing(self) -> None:
        response = client().get("/api/svc/boom", headers=HEADERS)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"
        assert "RuntimeError" not in str(response.json())
        assert "unexpected" not in str(response.json())

    def test_a_bare_exception_still_echoes_the_request_id(self) -> None:
        # Under FastAPI this needs the handler's help; here every response Django
        # produces flows back through the edge, a 500 included.
        response = client().get("/api/svc/boom", headers=HEADERS)

        assert response.headers["X-Request-ID"] == "req-1"

    def test_its_reason_reaches_the_completion_event(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        client().get("/api/svc/boom", headers=HEADERS)

        event = _last_event(capsys.readouterr().out)
        assert (event["outcome"], event["error_reason"]) == ("InternalError", "unexpected")

    def test_a_routing_404_is_answered_as_a_bare_status(self) -> None:
        # A different fact from an application-level NotFoundError — and JSON, where
        # Django's own page for it is HTML.
        response = client().get("/api/svc/no-such-route", headers=HEADERS)

        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}

    def test_a_method_the_view_does_not_define_is_a_bare_405(self) -> None:
        response = client().delete("/api/svc/success", headers=HEADERS)

        assert response.status_code == 405
        assert response.json() == {"detail": "Method Not Allowed"}
        assert "GET" in response.headers["Allow"]


class TestCompletionEventFields:
    def test_a_published_error_reports_its_fields_and_the_request_s(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        response = client().get("/api/svc/counted", headers=HEADERS)

        event = _last_event(capsys.readouterr().out)
        assert event["outcome"] == "CountedError"
        assert event["attempts"] == 3
        assert event["requested"] == "fast"
        assert "attempts" not in response.json()["error"]["details"]

    def test_the_success_line_is_assembled_like_a_refusal_s(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        client().get("/api/svc/success", headers=HEADERS)

        event = _last_event(capsys.readouterr().out)
        assert (event["route"], event["outcome"]) == ("GET /api/svc/success", "success")
        assert event["request_id"] == "req-1"
        assert (event["client_id"], event["sub"]) == ("cli-1", "user-1")
        assert (event["requested"], event["attempts"]) == ("fast", 1)


class TestTheLogLevelFollowsTheStatus:
    @staticmethod
    def _last_level(captured: str) -> str:
        return str(_last_event(captured)["level"])

    def test_a_5xx_is_error(self, capsys: pytest.CaptureFixture[str]) -> None:
        client().get("/api/svc/boom", headers=HEADERS)

        assert self._last_level(capsys.readouterr().out) == logging.getLevelName(logging.ERROR)

    def test_a_4xx_is_warning(self, capsys: pytest.CaptureFixture[str]) -> None:
        client().get("/api/svc/not-found", headers=HEADERS)

        assert self._last_level(capsys.readouterr().out) == logging.getLevelName(logging.WARNING)

    def test_a_routing_404_is_warning(self, capsys: pytest.CaptureFixture[str]) -> None:
        client().get("/api/svc/no-such-route", headers=HEADERS)

        assert self._last_level(capsys.readouterr().out) == logging.getLevelName(logging.WARNING)


class TestTheCaller:
    def test_a_view_reads_the_caller_the_edge_validated(self) -> None:
        response = client().get("/api/svc/whoami", headers=HEADERS)

        assert response.status_code == 200
        # One object both ways: DRF's `request.auth` and the typed handle.
        assert response.json() == {"subject": "user-1", "same_as_auth": True}

    def test_a_guarded_view_the_edge_did_not_authenticate_is_a_defect_not_a_401(self) -> None:
        # No caller in the scope: the real auth middleware would have refused the request,
        # so a view reached without one is a route the edge does not cover. Answered 500 —
        # a 401 would report the service's wiring as the caller's bad credentials.
        response = client().get("/api/svc/whoami", headers={"X-Request-ID": "req-1"})

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"

    def test_json_is_answered_whatever_the_caller_accepts(self) -> None:
        response = client().get("/api/svc/whoami", headers={**HEADERS, "Accept": "text/html"})

        assert response.status_code == 200
        assert response.headers["Content-Type"] == "application/json"
