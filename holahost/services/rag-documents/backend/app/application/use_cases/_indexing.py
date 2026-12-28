"""What the worker's two use cases share: the check made before every write of the worker
(spec §8.6)."""

from __future__ import annotations

from typing import TypeGuard

from domain.entities.document import Document
from domain.value_objects.document_status import DocumentStatus


def is_current(document: Document | None, version: int) -> TypeGuard[Document]:
    """The check: is upload `version` still the document's last, and still pending?

    Made under the document's lock before every write of the worker. Whatever it finds
    instead — no document, another version, another status — the answer is the same: the
    task was superseded, repeated, or outlived its document, and the run writes nothing.
    """
    return (
        document is not None
        and document.version == version
        and document.status is DocumentStatus.PENDING
    )
