"""A parser for the request that is not the form its route takes.

Like ``drf.py`` and ``fields.py``, importable only once ``setup_django`` has run.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import IO, Any

from django.http import QueryDict
from django.utils.datastructures import MultiValueDict
from rest_framework.parsers import BaseParser, DataAndFiles


class EmptyFormParser(BaseParser):
    """Reads a body of any other media type as a form with no fields.

    For a view that takes ``multipart/form-data``, listed **after** ``MultiPartParser``.
    A request sent as anything else then reaches the serializer as an empty form and is
    refused for the first field it lacks — the answer the FastAPI stack gives, where a form
    route handed JSON simply finds none of its form fields. Without it DRF refuses the
    media type before the serializer runs, and the same request would be told a different
    ``details.field`` depending on the stack that served it.

    The body is not read: there is nothing in it this route can use.
    """

    media_type = "*/*"

    def parse(
        self,
        stream: IO[Any],
        media_type: str | None = None,
        parser_context: Mapping[str, Any] | None = None,
    ) -> DataAndFiles[QueryDict, MultiValueDict[str, Any]]:
        return DataAndFiles(QueryDict(), MultiValueDict())
