"""DRF serializers — this service's wire shapes. Their peer is
`interface/fastapi/schemas.py`, which states the same shapes as Pydantic models.

The published contract is one document (`docs/openapi.json`), and what is here has to
accept and produce exactly what it describes. Types only, for the same reason as there:
lengths and emptiness are business rules the use cases enforce, with their own error and
the field's limit in `details`.
"""

from __future__ import annotations

from typing import Any

from holahost_django.fields import StrictCharField
from rest_framework import serializers

from domain.value_objects.document_status import DocumentStatus


class _UploadForm(serializers.Serializer[Any]):
    # An empty file is not refused here: it is a file the service was sent, and what is
    # wrong with it is the use case's to say (`EmptyDocumentError`).
    file = serializers.FileField(allow_empty_file=True)


class CreateDocumentForm(_UploadForm):
    """The multipart form of `POST /documents`."""

    # Present is all that is asked here. An empty name is a value like any other and goes
    # on to the use case, which refuses it with the name's own limit in `details` — a
    # serializer that refused it first would answer the same fault without the limit.
    name = StrictCharField()


class ReplaceDocumentForm(_UploadForm):
    """The multipart form of `PUT /documents/{id}`. `name` is optional: absent keeps the
    document's current name, while an empty one is a name the use case refuses."""

    name = StrictCharField(required=False)


class SearchRequestSerializer(serializers.Serializer[Any]):
    """Body of `POST /documents/{id}/search`."""

    query = StrictCharField()


class FailureSerializer(serializers.Serializer[Any]):
    """Why an upload failed: its identity and `details`, without a message — the shape the
    published `failure` variants describe."""

    code = serializers.CharField()
    details = serializers.DictField()


class DocumentSerializer(serializers.Serializer[Any]):
    """The one document representation shared by create, replace, and read."""

    document_id = serializers.CharField()
    name = serializers.CharField()
    mime_type = serializers.CharField()
    chunk_count = serializers.IntegerField()
    # The domain's values, as the FastAPI stack's `DocumentResponse` publishes them.
    status = serializers.ChoiceField(choices=[member.value for member in DocumentStatus])
    failure = FailureSerializer(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class SearchHitSerializer(serializers.Serializer[Any]):
    chunk_id = serializers.CharField()
    text = serializers.CharField()
    page = serializers.IntegerField(allow_null=True)
    score = serializers.FloatField()


class SearchResponseSerializer(serializers.Serializer[Any]):
    chunks = SearchHitSerializer(many=True, source="hits")
