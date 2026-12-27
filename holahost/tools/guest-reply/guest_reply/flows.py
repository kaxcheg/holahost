"""The sequence of calls behind each command — and nothing else.

The decisions taken here on what a service answered are the scenarios' own: a search that found
nothing leaves nothing to generate from; an upload still `pending` is read again; and an upload the
service could not index is deleted after `ingest` — nothing of it is worth keeping — but not after
`replace`, whose previous content is still served. Everything else is the order of the calls;
errors are the clients' and pass through as they are.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from guest_reply.clients.documents import Document, DocumentsClient
from guest_reply.clients.generation import GenerationClient, Usage
from guest_reply.errors import (
    CleanupFailure,
    DocumentNotFoundError,
    FileUnreadableError,
    GuestReplyError,
    IndexingNotFinishedError,
)
from guest_reply.prompt.render import render

INDEXING_WAIT_MAX = 15 * 60
"""The longest wait for an upload's indexing, in seconds: longer than the documents service lets
one indexing run take, with room for a queue ahead of it. Past it the operator is told the
`document_id` rather than left at a silent prompt."""

FIRST_PAUSE = 1.0
LONGEST_PAUSE = 10.0
"""The pause between reads of an upload's status, in seconds: from `FIRST_PAUSE`, doubling, up to
`LONGEST_PAUSE` — the interval the documents service asks of a caller, since every read counts
against its limit on reads of a document. A constant here, not a header: the service states it in
its contract."""

# Looked up at call time, so that the tests can run the waits on a fake clock.
_sleep = time.sleep
_clock = time.monotonic


@dataclass(frozen=True)
class Services:
    documents: DocumentsClient
    generation: GenerationClient
    model_alias: str


@dataclass(frozen=True)
class Answer:
    text: str
    chunks_used: int
    usage: Usage
    provider: str
    model: str


@dataclass(frozen=True)
class OneShot:
    document_id: str
    answer: Answer | None
    cleanup_failure: CleanupFailure | None


def ingest(services: Services, path: Path, name: str | None) -> Document:
    """UC-C1: one create call, then the wait; without `name`, the document takes the file's name.

    An upload the service could not index is deleted, so a failed `ingest` leaves nothing behind;
    its failure is what is raised, carrying the deletion's own failure if it had one.

    :raises FileUnreadableError: before any call.
    :raises IndexingNotFinishedError: as `wait_until_indexed`; the document is left as it is.
    """
    content = _read(path)
    accepted = services.documents.create(content, filename=path.name, name=name or path.name)
    document = wait_until_indexed(services, accepted.document_id)
    if document.failure is not None:
        error = document.failure.error()
        error.cleanup_failure = _delete(services, document.document_id)
        raise error
    return document


def replace(services: Services, document_id: str, path: Path, name: str | None) -> Document:
    """UC-C2: one replace call — never a delete and a create; atomicity is the service's — then
    the wait. A failure deletes nothing: the previous content is still what a search serves.

    :raises FileUnreadableError: before any call.
    :raises IndexingNotFinishedError: as `wait_until_indexed`.
    """
    content = _read(path)
    accepted = services.documents.replace(document_id, content, filename=path.name, name=name)
    document = wait_until_indexed(services, accepted.document_id)
    if document.failure is not None:
        raise document.failure.error()
    return document


def wait_until_indexed(services: Services, document_id: str) -> Document:
    """Read the document until its last upload's status is final — `indexed` or `failed` — and
    return it as last read; what a failure calls for is the caller's.

    Not a retry: the file is sent once, the service retries the indexing itself, and what repeats
    is a read. It gives up rather than pause past `INDEXING_WAIT_MAX`.

    :raises IndexingNotFinishedError: still `pending` after `INDEXING_WAIT_MAX`.
    """
    deadline = _clock() + INDEXING_WAIT_MAX
    pause = FIRST_PAUSE
    while True:
        document = services.documents.get(document_id)
        if document.status != "pending":
            return document
        if _clock() + pause > deadline:
            raise IndexingNotFinishedError(
                f"document {document_id} was still not indexed after "
                f"{INDEXING_WAIT_MAX // 60} min",
                details={"document_id": document_id},
            )
        _sleep(pause)
        pause = min(pause * 2, LONGEST_PAUSE)


def ask(services: Services, document_id: str, guest_message: str) -> Answer | None:
    """UC-C3: search, then generate from what was found.

    `None` when the search found nothing: generation is then not called, since an answer without
    context would read as grounded when it is not.
    """
    chunks = services.documents.search(document_id, guest_message)
    if not chunks:
        return None
    system, messages = render(chunks, guest_message)
    generated = services.generation.generate(
        system=system, messages=messages, model=services.model_alias
    )
    return Answer(
        text=generated.text,
        chunks_used=len(chunks),
        usage=generated.usage,
        provider=generated.provider,
        model=generated.model,
    )


def ask_from_file(services: Services, path: Path, guest_message: str) -> OneShot:
    """UC-C4: upload, wait, ask, and delete the document whatever came after the upload —
    nothing outlives the run.

    A refused upload stops here: the service accepted nothing, so there is nothing to delete. From
    its acceptance on there is a temporary document, and a failure of anything after it — a failed
    indexing and a wait that ran out included — is re-raised after the deletion, carrying the
    deletion's own failure if it had one: the deletion never replaces it. A failure of the
    deletion alone comes back in the result, beside the answer it did not prevent.
    """
    content = _read(path)
    accepted = services.documents.create(content, filename=path.name, name=path.name)
    document_id = accepted.document_id
    try:
        document = wait_until_indexed(services, document_id)
        if document.failure is not None:
            raise document.failure.error()
        answer = ask(services, document_id, guest_message)
    except GuestReplyError as error:
        error.cleanup_failure = _delete(services, document_id)
        raise
    except BaseException as error:
        # A defect or an interrupt: the document is still deleted, and a failure to is noted.
        failure = _delete(services, document_id)
        if failure is not None:
            error.add_note(
                f"the temporary document {failure.document_id} was not deleted: "
                f"{failure.error.code}"
            )
        raise
    return OneShot(
        document_id=document_id,
        answer=answer,
        cleanup_failure=_delete(services, document_id),
    )


def remove(services: Services, document_id: str) -> None:
    """UC-C5: one delete call. A missing document is an error, not a success."""
    services.documents.delete(document_id)


def _read(path: Path) -> bytes:
    """The file's bytes, as they are: never parsed, never executed."""
    try:
        return path.read_bytes()
    except OSError as error:
        raise FileUnreadableError(
            f"cannot read {path}: {error.strerror or error}", details={"path": str(path)}
        ) from error


def _delete(services: Services, document_id: str) -> CleanupFailure | None:
    try:
        services.documents.delete(document_id)
    except DocumentNotFoundError:
        # Already gone: nothing is left behind, which is all the deletion is for.
        return None
    except GuestReplyError as error:
        return CleanupFailure(document_id=document_id, error=error)
    return None
