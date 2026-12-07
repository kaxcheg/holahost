"""`JsonOnlyNegotiation` — the one representation, looked for rather than assumed.

That a caller asking for something else is still answered JSON is shown end to end in
`test_error_handlers.py`; here is what the class does with the renderers it is handed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from django.http import HttpRequest
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.request import Request

from holahost_django.negotiation import JsonOnlyNegotiation


class _Html(BaseRenderer):
    media_type = "text/html"
    format = "html"

    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> bytes:
        return b""


def _request() -> Request:
    return Request(HttpRequest())


def test_the_json_renderer_is_chosen_wherever_it_stands() -> None:
    # A view that lists another renderer first is still answered JSON: the choice does
    # not rest on the order, nor on the platform's default being the only renderer.
    json_renderer = JSONRenderer()

    renderers = [_Html(), json_renderer]

    chosen, media_type = JsonOnlyNegotiation().select_renderer(_request(), renderers)

    assert chosen is json_renderer
    assert media_type == "application/json"


def test_a_view_without_a_json_renderer_is_a_wiring_defect() -> None:
    with pytest.raises(RuntimeError, match="no JSONRenderer"):
        JsonOnlyNegotiation().select_renderer(_request(), [_Html()])
