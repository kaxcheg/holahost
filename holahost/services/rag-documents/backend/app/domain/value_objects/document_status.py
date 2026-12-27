"""The state of a document's last upload."""

from __future__ import annotations

from enum import StrEnum


class DocumentStatus(StrEnum):
    """Where a document's **last upload** stands — not whether the document can be
    searched: content indexed from an earlier upload stays served while a newer one is
    `PENDING` and after a newer one `FAILED`.

    The values are stored as they are and published as they are, so renaming one is a
    schema migration and a contract change.
    """

    PENDING = "pending"
    INDEXED = "indexed"
    FAILED = "failed"
