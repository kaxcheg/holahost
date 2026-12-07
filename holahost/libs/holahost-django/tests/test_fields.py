"""Strict fields: a request is typed by the published schema, not by DRF's leniency.

Each case is a request the FastAPI stack refuses (Pydantic, strict) and DRF's stock fields
would serve. Tested over HTTP, since what matters is the answer on the wire.
"""

from __future__ import annotations

from typing import Any

import pytest

from holahost_django.error_handlers import first_error_field
from tests.support import HEADERS, client


def _post(body: Any) -> tuple[int, Any]:
    response = client().post("/api/svc/validated", json=body, headers=HEADERS)
    return response.status_code, response.json()


def _refused_field(body: Any) -> str:
    status, answer = _post(body)
    assert status == 422, answer
    return str(answer["error"]["details"]["field"])


class TestTypesAreNotCoerced:
    def test_a_well_typed_body_is_accepted(self) -> None:
        status, answer = _post({"x": 1, "title": "  kept as sent  ", "ratio": 2})

        assert status == 200
        assert answer == {"x": 1, "title": "  kept as sent  ", "ratio": 2.0}

    @pytest.mark.parametrize("value", ["5", 5.0, True, None], ids=["str", "float", "bool", "null"])
    def test_an_integer_is_a_json_integer(self, value: Any) -> None:
        assert _refused_field({"x": value}) == "x"

    @pytest.mark.parametrize("value", [5, 1.5, True, ["a"]], ids=["int", "float", "bool", "list"])
    def test_a_string_is_a_json_string(self, value: Any) -> None:
        assert _refused_field({"x": 1, "title": value}) == "title"

    def test_a_blank_string_is_the_use_case_s_to_refuse(self) -> None:
        status, answer = _post({"x": 1, "title": ""})

        assert status == 200
        assert answer["title"] == ""

    @pytest.mark.parametrize("value", ["0.5", True], ids=["str", "bool"])
    def test_a_float_is_a_json_number(self, value: Any) -> None:
        assert _refused_field({"x": 1, "ratio": value}) == "ratio"


class TestUnknownFields:
    def test_an_undeclared_field_is_refused(self) -> None:
        assert _refused_field({"x": 1, "titel": "typo"}) == "titel"

    def test_a_declared_field_s_error_is_reported_first(self) -> None:
        # Unknown fields come after the declared ones, as in the FastAPI stack.
        assert _refused_field({"titel": "typo", "x": "1"}) == "x"


class TestTheReportedField:
    def test_a_nested_item_s_field_is_named_by_its_own_name(self) -> None:
        assert _refused_field({"x": 1, "items": [{"role": "ok"}, {"role": 5}]}) == "role"

    def test_a_nested_item_that_is_not_an_object_is_named_by_its_index(self) -> None:
        assert _refused_field({"x": 1, "items": [{"role": "ok"}, "nope"]}) == "1"

    def test_a_nested_list_that_is_not_a_list_is_named_by_the_field(self) -> None:
        assert _refused_field({"x": 1, "items": "nope"}) == "items"

    @pytest.mark.parametrize(
        ("detail", "expected"),
        [
            ({"query": ["This field is required."]}, "query"),
            ({"non_field_errors": ["Invalid data."]}, "body"),
            ({"stop": {0: ["Not a valid string."]}}, "0"),
            ({"messages": [{}, {"content": ["Not a valid string."]}]}, "content"),
            ({"messages": {"non_field_errors": ["Expected a list of items."]}}, "messages"),
            (["Invalid data."], "body"),
            ({}, "body"),
        ],
    )
    def test_first_error_field(self, detail: object, expected: str) -> None:
        assert first_error_field(detail) == expected
