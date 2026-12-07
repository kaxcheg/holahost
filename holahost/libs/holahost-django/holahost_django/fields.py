"""Serializer fields that accept what the published schema says, and nothing it does not.

A service publishes one contract (its ``docs/openapi.json``) and serves it from two stacks,
so a request must be accepted or refused the same way by both. DRF's stock fields are
lenient where the contract is not: ``CharField`` takes a number and stringifies it,
``IntegerField`` takes ``"5"``, a serializer ignores a field it does not know. Each of
those would serve, from the Django stack, a request the FastAPI stack refuses.

The fields below validate **types** only. Ranges and lengths are the use case's to judge —
it trusts no command to have come through a schema — so a bound declared here too would
answer one fault with two different ``details.field``s.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail, ValidationError

UNKNOWN_FIELD_CODE = "unknown"


class StrictCharField(serializers.CharField):
    """A string, as sent: not coerced from another type, not trimmed, blank allowed.

    Blank is allowed and whitespace kept because both are the use case's to refuse — with
    its own error and the field's own limit in ``details`` — and a serializer that trimmed
    or rejected first would hand it a different value than the caller sent.
    """

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("allow_blank", True)
        kwargs.setdefault("trim_whitespace", False)
        super().__init__(**kwargs)

    def to_internal_value(self, data: Any) -> str:
        if not isinstance(data, str):
            self.fail("invalid")
        return str(super().to_internal_value(data))


class StrictIntegerField(serializers.IntegerField):
    """A JSON integer: not a string of digits, not a float, not a boolean."""

    def to_internal_value(self, data: Any) -> int:
        # `bool` first: it is a subclass of `int`, and `true` is not a count.
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("invalid")
        return int(super().to_internal_value(data))


class StrictFloatField(serializers.FloatField):
    """A JSON number: an integer passes for a float, a string or a boolean does not."""

    def to_internal_value(self, data: Any) -> float:
        if isinstance(data, bool) or not isinstance(data, int | float):
            self.fail("invalid")
        return float(super().to_internal_value(data))


class StrictSerializer(serializers.Serializer[Any]):
    """A serializer that refuses a field it does not declare.

    A misspelt optional field refused rather than ignored: ignored, it would serve the
    request with the default the caller meant to change.

    The unknown fields are reported after the declared ones, so the error a caller is
    told about first is the same one the FastAPI stack names.
    """

    def to_internal_value(self, data: Any) -> Any:
        errors: dict[str, Any] = {}
        value: Any = None
        try:
            value = super().to_internal_value(data)
        except ValidationError as error:
            if not isinstance(error.detail, dict):
                raise
            errors.update(error.detail)
        if isinstance(data, Mapping):
            for name in data:
                if name not in self.fields:
                    errors[str(name)] = [ErrorDetail("Unknown field.", code=UNKNOWN_FIELD_CODE)]
        if errors:
            raise ValidationError(errors)
        return value
