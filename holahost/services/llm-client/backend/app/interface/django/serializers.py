"""DRF serializers — this service's wire shapes. Their peer is
`interface/fastapi/schemas.py`, which states the same shapes as Pydantic models.

The published contract is one document (`docs/openapi.json`), and what is here has to
accept and produce exactly what it describes.

The request serializers publish types, not ranges, for the reason the Pydantic models do:
the use case judges every field itself — it trusts no command to have come through a
schema — so a bound declared here too would answer one fault with two different
`details.field`s. And they are strict in the two ways those models are: a misspelt optional
field is refused rather than ignored (ignored, it would serve the request with the default
the caller meant to change), and a type is enforced rather than coerced (DRF's stock fields
would serve `"temperature": true` as 1.0). An integer still passes for a float.
"""

from __future__ import annotations

from typing import Any

from holahost_django.fields import (
    StrictCharField,
    StrictFloatField,
    StrictIntegerField,
    StrictSerializer,
)
from rest_framework import serializers

from application.dto.generation import GenerateResult

FINISH_REASONS = frozenset({"stop", "max_tokens"})
"""What `finish_reason` may be on the wire — the enumeration the contract publishes."""


class MessageSerializer(StrictSerializer):
    role = StrictCharField()
    content = StrictCharField()


class GenerateRequestSerializer(StrictSerializer):
    """Body of `POST /generate`. What each field means is in `docs/openapi.json`, where
    its published description is."""

    model = StrictCharField()
    system = StrictCharField(required=False, default="")
    messages = MessageSerializer(many=True)
    max_tokens = StrictIntegerField(required=False, allow_null=True, default=None)
    temperature = StrictFloatField(required=False, allow_null=True, default=None)
    stop = serializers.ListField(
        child=StrictCharField(), required=False, allow_null=True, default=None
    )


class UsageSerializer(serializers.Serializer[Any]):
    input_tokens = serializers.IntegerField()
    output_tokens = serializers.IntegerField()


class GenerateResponseSerializer(serializers.Serializer[Any]):
    """The answer. `attempts`, `provider_timeouts` and `provider_ms` are not part of it —
    they are what the completion event reports."""

    text = serializers.CharField()
    # The whole result, read for its two counts: the response nests what the result
    # carries flat.
    usage = UsageSerializer(source="*")
    provider = serializers.CharField()
    model = serializers.CharField()
    finish_reason = serializers.CharField()
    downgraded = serializers.BooleanField()
    failed_over = serializers.BooleanField()

    def to_representation(self, instance: GenerateResult) -> dict[str, Any]:
        # Checked on the way out, as the FastAPI stack's response model checks it on
        # construction: a stop reason outside the enumeration is a defect, answered 500,
        # rather than a value the contract never published.
        if instance.finish_reason not in FINISH_REASONS:
            raise ValueError(
                f"finish_reason {instance.finish_reason!r} is outside the published "
                f"enumeration {sorted(FINISH_REASONS)}"
            )
        return super().to_representation(instance)
