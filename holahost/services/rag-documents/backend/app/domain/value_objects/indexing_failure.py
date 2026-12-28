"""Why a document's last upload could not be indexed."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from domain.exceptions import DomainValidationError

JsonScalar = str | int | float | bool | None

_NO_DETAILS: Mapping[str, JsonScalar] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class IndexingFailure:
    """The reason an upload ended `failed`, in the shape an error has on the wire: an
    identity and that identity's details.

    Neither comes from a caller — whoever records the failure chooses both — so a
    violation here is a defect and carries no `field`.

    :param code: The failure's identity: the name of the error that refused the upload.
        Non-blank.
    :param details: That identity's values (a limit, the actual number), keyed by name.
        Only what JSON can spell — it is stored as JSON and read back as a flat object:
        string keys, and values that are JSON scalars (which `NaN` and the infinities
        are not). Copied on construction and read-only afterwards.
    """

    code: str
    details: Mapping[str, JsonScalar] = field(default=_NO_DETAILS)

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise DomainValidationError("IndexingFailure code must not be blank")
        for key, value in self.details.items():
            if not isinstance(key, str):
                raise DomainValidationError(f"IndexingFailure details key {key!r} must be a string")
            if not _is_json_scalar(value):
                raise DomainValidationError(
                    f"IndexingFailure details[{key!r}] must be a JSON scalar, got {value!r}"
                )
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))

    def __hash__(self) -> int:
        # Written out: the generated one would hash the mapping itself, which cannot be.
        return hash((self.code, frozenset(self.details.items())))


def _is_json_scalar(value: object) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, str | int | bool)
