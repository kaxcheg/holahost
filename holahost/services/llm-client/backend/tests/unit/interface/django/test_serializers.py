"""The request and response serializers of `POST /generate`. Their peer is
`tests/unit/interface/fastapi/test_schemas.py`, which holds the Pydantic models to the same
shapes — the cases here are the same ones, less what is only the published schema's.

The serializers are reached through a helper rather than imported at the top: Django REST
Framework reads Django's settings as it loads, and `ensure_django` sets them first.
"""

from __future__ import annotations

from typing import Any

import pytest
from tests._support.django import ensure_django

from application.dto.generation import GenerateResult


def _request(**fields: object) -> Any:
    """The request serializer over a minimal valid body with `fields` on top, not yet
    validated."""
    ensure_django()
    from interface.django.serializers import GenerateRequestSerializer

    body: dict[str, object] = {
        "model": "fast",
        "messages": [{"role": "user", "content": "What time is check-in?"}],
    }
    return GenerateRequestSerializer(data={**body, **fields})


def _valid(**fields: object) -> dict[str, Any]:
    serializer = _request(**fields)
    assert serializer.is_valid(), serializer.errors
    validated: dict[str, Any] = serializer.validated_data
    return validated


def _response(result: GenerateResult) -> dict[str, Any]:
    ensure_django()
    from interface.django.serializers import GenerateResponseSerializer

    data: dict[str, Any] = GenerateResponseSerializer(result).data
    return data


def _result(**fields: object) -> GenerateResult:
    values: dict[str, object] = {
        "text": "From 15:00.",
        "input_tokens": 120,
        "output_tokens": 8,
        "provider": "anthropic",
        "model": "claude-haiku-4-5",
        "finish_reason": "stop",
        "downgraded": False,
        "failed_over": False,
        "attempts": 1,
        "provider_timeouts": 0,
        "provider_ms": 900,
    }
    return GenerateResult(**{**values, **fields})  # type: ignore[arg-type]


class TestGenerateRequestSerializer:
    def test_optional_fields_default_to_absent_and_system_to_empty(self) -> None:
        body = _valid()

        assert body["system"] == ""
        assert (body["max_tokens"], body["temperature"], body["stop"]) == (None, None, None)
        assert body["messages"][0]["content"] == "What time is check-in?"

    def test_a_misspelt_field_is_refused_rather_than_ignored(self) -> None:
        # Ignored, `max_token` would serve the request with the default ceiling the caller
        # meant to change.
        assert not _request(max_token=5).is_valid()

    def test_a_misspelt_message_field_is_refused(self) -> None:
        assert not _request(messages=[{"role": "user", "text": "hi"}]).is_valid()

    def test_the_ceiling_is_left_to_the_use_case(self) -> None:
        # The use case truncates a larger value; a serializer bound would refuse it first.
        assert _valid(max_tokens=5000)["max_tokens"] == 5000

    @pytest.mark.parametrize(
        "fields", [{"temperature": True}, {"max_tokens": True}, {"max_tokens": 5.0}]
    )
    def test_a_wrong_type_is_refused_rather_than_coerced(self, fields: dict[str, object]) -> None:
        assert not _request(messages=[], **fields).is_valid()

    def test_an_integer_temperature_is_a_number_all_the_same(self) -> None:
        assert _valid(messages=[], temperature=1)["temperature"] == 1.0

    def test_ranges_are_judged_by_the_use_case_not_the_serializer(self) -> None:
        # One owner per rule, so an out-of-range value answers with one `details.field`.
        body = _valid(temperature=3.0, stop=[""], messages=[])

        assert (body["temperature"], body["stop"], body["messages"]) == (3.0, [""], [])


class TestGenerateResponseSerializer:
    def test_nests_usage_and_leaves_the_event_only_figures_out(self) -> None:
        assert _response(_result(downgraded=True)) == {
            "text": "From 15:00.",
            "usage": {"input_tokens": 120, "output_tokens": 8},
            "provider": "anthropic",
            "model": "claude-haiku-4-5",
            "finish_reason": "stop",
            "downgraded": True,
            "failed_over": False,
        }

    def test_a_finish_reason_outside_the_enumeration_is_a_defect(self) -> None:
        with pytest.raises(ValueError, match="finish_reason"):
            _response(_result(finish_reason="tool_use"))
