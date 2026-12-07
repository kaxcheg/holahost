"""The generation view — the Django REST Framework binding. Its peer is
`interface/fastapi/router.py`.

What the view *does* is in `interface/http/operations.py`, which both stacks call. What is
here is DRF's own half: parsing the request with a serializer, taking the use case from
`dependencies`, and shaping the answer.

Authentication is not here either. The edge validated the caller before Django saw the
request; the platform's default authentication and permission classes (set in the DRF
settings by `holahost_django`) hand it to the view and fail closed without it.

Every view names its methods in `http_method_names`: left to its default, a DRF view
answers `OPTIONS` with a description of itself and `HEAD` as a `GET`, neither of which the
published contract lists.
"""

from __future__ import annotations

from holahost_django.auth import current_token, edge_scope
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.dto.generation import MessageInput
from interface.django import dependencies
from interface.django.serializers import GenerateRequestSerializer, GenerateResponseSerializer
from interface.http import operations

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"


class GenerateView(APIView):
    """`POST /generate`"""

    http_method_names = ("post",)
    parser_classes = (JSONParser,)

    def post(self, request: Request) -> Response:
        body = GenerateRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        fields = body.validated_data

        result = operations.generate(
            edge_scope(request),
            current_token(request),
            dependencies.get_generate_use_case(),
            model=fields["model"],
            system=fields["system"],
            messages=[
                MessageInput(role=message["role"], text=message["content"])
                for message in fields["messages"]
            ],
            max_tokens=fields["max_tokens"],
            temperature=fields["temperature"],
            stop=fields["stop"],
            # Absent is `None`; present, whatever it holds is the use case's to judge.
            idempotency_key=request.headers.get(IDEMPOTENCY_KEY_HEADER),
        )
        return Response(GenerateResponseSerializer(result).data)
