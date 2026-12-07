"""What representation a Django REST Framework view answers in: JSON, and only JSON."""

from __future__ import annotations

from typing import Any

from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.request import Request


class JsonOnlyNegotiation(DefaultContentNegotiation):
    """Answers JSON whatever the request's ``Accept`` header says.

    The published contract has one representation. DRF's default negotiation would answer
    ``406`` to a caller that asked for anything else — a status the contract does not
    list, for a request the FastAPI stack serves.

    The JSON renderer is looked for among the view's own rather than taken to be the first
    of them. The platform's settings make it the default, but a view may name its own
    ``renderer_classes``, and one that left JSON out would otherwise be answered in
    whatever stood first — by a class called JSON-only.
    """

    def select_renderer(
        self,
        request: Request,
        renderers: Any,
        format_suffix: str | None = None,
    ) -> tuple[BaseRenderer, str]:
        """The view's JSON renderer.

        Raises:
            RuntimeError: the view has none. A wiring defect of the view, not something
                the caller asked for — so not a ``406``.
        """
        for renderer in renderers:
            if isinstance(renderer, JSONRenderer):
                return renderer, str(renderer.media_type)
        raise RuntimeError(
            "no JSONRenderer among the view's renderers — the contract has one "
            "representation, and a view that sets `renderer_classes` has to keep it"
        )
