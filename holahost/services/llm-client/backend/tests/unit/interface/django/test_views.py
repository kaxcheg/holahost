"""`POST /generate` on Django's routes alone: the use case runs over fakes, authentication
is a stub. The cases `tests/unit/interface/fastapi/test_router.py` holds the FastAPI route
to, and the few that are DRF's own to get wrong.

The middleware stack and its order are the edge's and are exercised end to end in
`tests/integration/interface/http`; what is asserted here is the view's own work — the
command it builds, the response it maps, and the completion event it writes.

Nothing of `interface.django` is imported at the top of this module: its views import
Django REST Framework, which reads Django's settings as it loads. `build_views_app` sets
Django up first; the use case is then replaced by dotted path.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from holahost_auth import TokenContext
from holahost_http.testing import AsgiClient
from tests._support.builders import CLIENT, HAIKU, exhausted_budget, make_generation, make_usage
from tests._support.django import build_views_app
from tests._support.generate import Harness, build_use_case, ok

from config.logging import configure_logging
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.client_id import ClientId
from domain.value_objects.finish_reason import FinishReason
from interface.http.api_base import API_BASE_URL

_URL = f"{API_BASE_URL}/generate"
_HEADERS = {"X-Request-ID": "req-42"}
_TOKEN = TokenContext(subject=CLIENT, client_id=CLIENT, roles=(), act=None)
_DEPENDENCIES = "interface.django.dependencies"


def _body(**fields: object) -> dict[str, object]:
    body: dict[str, object] = {
        "model": "fast",
        "system": "You answer guests.",
        "messages": [{"role": "user", "content": "What time is check-in?"}],
    }
    return {**body, **fields}


def _client(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, *, token: TokenContext | None = _TOKEN
) -> AsgiClient:
    configure_logging()
    client = AsgiClient(build_views_app(token), raise_app_exceptions=False)
    # After the app is built: the module can only be imported once Django is up.
    monkeypatch.setattr(f"{_DEPENDENCIES}.get_generate_use_case", lambda: harness.use_case)
    return client


def _events(captured: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in captured.strip().splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("event") == "op_completed"]


class TestTheAnswer:
    def test_generation_answers_with_the_model_that_answered_and_its_usage(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answer = make_generation(text="From 15:00.", usage=make_usage(120, 8))
        h = build_use_case(script={HAIKU.id.value: [ok(generation=answer)]})

        response = _client(h, monkeypatch).post(_URL, json=_body(), headers=_HEADERS)

        assert response.status_code == 200
        assert response.json() == {
            "text": "From 15:00.",
            "usage": {"input_tokens": 120, "output_tokens": 8},
            "provider": "anthropic",
            "model": "claude-haiku-4-5",
            "finish_reason": "stop",
            "downgraded": False,
            "failed_over": False,
        }

    def test_the_request_reaches_the_provider_as_it_was_sent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = build_use_case()

        _client(h, monkeypatch).post(
            _URL,
            json=_body(max_tokens=300, temperature=0.2, stop=["\n\n"]),
            headers=_HEADERS,
        )

        [call] = h.generation.calls
        assert call.system == "You answer guests."
        assert [message.text for message in call.messages] == ["What time is check-in?"]
        assert (call.max_tokens, call.temperature, call.stop) == (300, 0.2, ["\n\n"])
        assert call.request_id == "req-42"

    def test_a_stop_at_the_ceiling_is_published_as_max_tokens(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answer = make_generation(finish_reason=FinishReason.MAX_TOKENS)
        h = build_use_case(script={HAIKU.id.value: [ok(generation=answer)]})

        response = _client(h, monkeypatch).post(_URL, json=_body(), headers=_HEADERS)

        assert response.json()["finish_reason"] == "max_tokens"


class TestTheCommand:
    def test_the_caller_is_the_token_s_never_the_body_s(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = build_use_case()

        _client(h, monkeypatch).post(
            _URL, json=_body(), headers={**_HEADERS, "Idempotency-Key": "k-1"}
        )

        assert h.idempotency.begun == [(CLIENT, "k-1")]
        [record] = h.usage.added
        assert record.client_id == ClientId(CLIENT)

    def test_a_caller_named_in_the_body_is_an_unknown_field(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = build_use_case()

        response = _client(h, monkeypatch).post(
            _URL, json=_body(client_id="someone-else"), headers=_HEADERS
        )

        assert response.status_code == 422
        assert response.json()["error"]["details"]["field"] == "client_id"
        assert h.generation.calls == []

    def test_without_the_header_no_key_is_claimed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        h = build_use_case()

        _client(h, monkeypatch).post(_URL, json=_body(), headers=_HEADERS)

        assert h.idempotency.begun == []

    def test_a_key_past_its_limit_is_refused_by_the_use_case(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = build_use_case()

        response = _client(h, monkeypatch).post(
            _URL, json=_body(), headers={**_HEADERS, "Idempotency-Key": "k" * 129}
        )

        assert response.status_code == 422
        assert response.json()["error"]["details"] == {"field": "idempotency_key", "limit": 128}


class TestTheCompletionEvent:
    def test_success_writes_one_event_with_the_service_s_fields(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        h = build_use_case()

        _client(h, monkeypatch).post(_URL, json=_body(), headers=_HEADERS)

        [event] = _events(capsys.readouterr().out)
        assert event["route"] == f"POST {_URL}"
        assert event["outcome"] == "success"
        assert (event["request_id"], event["client_id"], event["sub"]) == ("req-42", CLIENT, CLIENT)
        assert event["requested_model"] == "fast"
        assert (event["provider"], event["model"]) == ("anthropic", "claude-haiku-4-5")
        assert (event["attempts"], event["provider_timeouts"]) == (1, 0)
        assert (event["downgraded"], event["failed_over"]) == (False, False)
        assert event["provider_ms"] == 1000
        assert "text" not in event

    def test_a_refusal_carries_what_was_asked_for(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        h = build_use_case()

        response = _client(h, monkeypatch).post(_URL, json=_body(model="huge"), headers=_HEADERS)

        [event] = _events(capsys.readouterr().out)
        assert response.status_code == 400
        assert (event["outcome"], event["requested_model"]) == ("UnknownModelError", "huge")


class TestBudgetRefusal:
    def test_answers_429_with_the_seconds_until_the_window_resets(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = build_use_case(budgets=[exhausted_budget(BudgetScope.CLIENT, ClientId(CLIENT))])

        response = _client(h, monkeypatch).post(_URL, json=_body(), headers=_HEADERS)

        assert response.status_code == 429
        assert response.json()["error"]["details"]["scope"] == "client"
        assert int(response.headers["Retry-After"]) >= 1


class TestWhatTheViewAnswersOnlyWhenAsked:
    """DRF answers `OPTIONS` with a description of the view unless a view says otherwise.
    The published contract lists `POST` alone."""

    @pytest.mark.parametrize("method", ["OPTIONS", "GET", "PUT"])
    def test_a_method_the_contract_does_not_list_is_405(
        self, monkeypatch: pytest.MonkeyPatch, method: str
    ) -> None:
        response = _client(build_use_case(), monkeypatch).request(method, _URL, headers=_HEADERS)

        assert response.status_code == 405
        assert response.headers["Allow"] == "POST"


class TestAViewTheEdgeDidNotAuthenticate:
    def test_is_a_service_defect_not_a_401(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # No caller in the scope. The real edge never lets such a request through, so a
        # view reached without one is a route the edge does not cover.
        h = build_use_case()

        response = _client(h, monkeypatch, token=None).post(_URL, json=_body(), headers=_HEADERS)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"
        assert h.generation.calls == []


class TestTheResponseSerializer:
    def test_a_finish_reason_outside_the_enumeration_is_a_defect(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The FastAPI stack's response model refuses it on construction; here it is
        # refused on the way out. Either way it is answered 500, never published.
        _client(build_use_case(), monkeypatch)  # sets Django up, so the serializer imports
        from application.dto.generation import GenerateResult
        from interface.django.serializers import GenerateResponseSerializer

        result = GenerateResult(
            text="x",
            input_tokens=1,
            output_tokens=1,
            provider="anthropic",
            model="claude-haiku-4-5",
            finish_reason="tool_use",
            downgraded=False,
            failed_over=False,
            attempts=1,
            provider_timeouts=0,
            provider_ms=1,
        )

        with pytest.raises(ValueError, match="tool_use"):
            _ = GenerateResponseSerializer(result).data
