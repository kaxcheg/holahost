"""The `Document` entity."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from domain.entities.chunk import Chunk
from domain.exceptions import ChunkCountExceededError, DomainValidationError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

MAX_CHUNKS_PER_DOCUMENT = 500


@dataclass(eq=False)
class Document:
    """A document — the aggregate root for its `Chunk`s: a chunk is never created,
    replaced, or removed except through `complete` here, which is where "chunks belong
    to this document" and "at least one chunk" are enforced. `Chunk` itself has no
    repository, no update, and dies with its document.

    The fields say two different things, and must not be read as one:

    - `status`, `failure`, `version` and `attempts` describe the **last upload**;
    - `mime_type`, `chunk_count` and `chunks` describe **what a search serves** — the
      last upload that was indexed. A pending or failed upload does not touch them.

    `owner` is fixed at creation; transferring ownership is out of scope. Equality and
    hashing are by `id`, which is what `eq=False` plus the hand-written
    `__eq__`/`__hash__` below achieve.

    :param id: Self-generated identifier.
    :param owner: Immutable after creation.
    :param name: A label: `submit` changes it at once, whatever becomes of the upload.
    :param mime_type: The format of the served content; until something is indexed, the
        format of the first upload.
    :param chunk_count: 0..MAX_CHUNKS_PER_DOCUMENT, 0 only until the first upload is
        indexed — persisted independently of `chunks` so it is available without
        loading them (`from_repo` never does).
    :param status: The state of the last upload.
    :param failure: Why the last upload failed; set if and only if `status` is `FAILED`.
    :param version: The number of the last upload: 1 at creation, +1 per `submit`.
    :param attempts: How many times the indexing of the last upload has started.
    :param created_at: UTC, aware, set once at creation.
    :param updated_at: UTC, aware; >= created_at. Changes on exactly two events — the
        served content is swapped (`complete`), or the name changes (`submit`).
    :param chunks: The chunks an upload was just indexed into, or `None` when not
        loaded — only `complete` ever populates this; `from_repo` never does (no use
        case needs chunk contents back from a plain read, only `chunk_count`).
    """

    id: DocumentId
    owner: OwnerSubject
    name: DocumentName
    mime_type: MimeType
    chunk_count: int
    status: DocumentStatus
    failure: IndexingFailure | None
    version: int
    attempts: int
    created_at: datetime
    updated_at: datetime
    chunks: list[Chunk] | None = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Document):
            return NotImplemented
        return self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    @classmethod
    def create(
        cls,
        id: DocumentId,
        owner: OwnerSubject,
        name: DocumentName,
        mime_type: MimeType,
    ) -> Document:
        """Create a new document, pending its first upload: version 1, nothing served
        yet, matching timestamps."""
        now = datetime.now(tz=UTC)
        return cls(
            id=id,
            owner=owner,
            name=name,
            mime_type=mime_type,
            chunk_count=0,
            status=DocumentStatus.PENDING,
            failure=None,
            version=1,
            attempts=0,
            created_at=now,
            updated_at=now,
        )

    @classmethod
    def from_repo(
        cls,
        id: DocumentId,
        owner: OwnerSubject,
        name: DocumentName,
        mime_type: MimeType,
        chunk_count: int,
        status: DocumentStatus,
        failure: IndexingFailure | None,
        version: int,
        attempts: int,
        created_at: datetime,
        updated_at: datetime,
    ) -> Document:
        """Reconstruct a document from storage — no regeneration, no re-validation.
        `chunks` is left `None`: a plain read never needs chunk contents back."""
        return cls(
            id=id,
            owner=owner,
            name=name,
            mime_type=mime_type,
            chunk_count=chunk_count,
            status=status,
            failure=failure,
            version=version,
            attempts=attempts,
            created_at=created_at,
            updated_at=updated_at,
        )

    def submit(self, name: DocumentName | None = None) -> None:
        """Open the next upload: the next version, pending, nothing attempted, no
        failure. Valid from any state — a new upload supersedes one still pending.

        What a search serves is not touched: it changes when this upload is indexed
        (`complete`), and stays as it is if the upload fails. A `name` that differs from
        the current one renames the document at once and bumps `updated_at`; accepting
        an upload does not by itself.
        """
        self.version += 1
        self.status = DocumentStatus.PENDING
        self.attempts = 0
        self.failure = None
        if name is not None and name != self.name:
            self.name = name
            self._touch()

    # `start_attempt`, `complete` and `fail` are each told which upload they are for: the
    # run that calls them read the document in a transaction of its own, and may be
    # holding a task a newer upload superseded. Its check comes first and skips quietly;
    # these refuse loudly what a forgotten check would let through.

    def start_attempt(self, version: int) -> None:
        """Count one start of the indexing of upload `version`.

        :raises DomainValidationError: with `field` unset — `version` is not the last
            upload, or the upload is not pending.
        """
        self._require_pending("start_attempt", version)
        self.attempts += 1

    def complete(self, version: int, mime_type: MimeType, chunks: list[Chunk]) -> None:
        """Upload `version` was indexed: its format and its full chunk set become what a
        search serves, and `updated_at` is bumped.

        :raises ChunkCountExceededError: more than `MAX_CHUNKS_PER_DOCUMENT` chunks — the
            one invariant here that is the owner's to fix (`TooManyChunksError`), which is
            why it has a type of its own for the caller to select.
        :raises DomainValidationError: with `field` unset — `version` is not the last
            upload, the upload is not pending, `chunks` is empty, or holds a chunk
            belonging to another document. Each is structurally unreachable, so each is an
            internal defect.
        """
        self._require_pending("complete", version)
        _validate_chunks(self.id, chunks)
        self.status = DocumentStatus.INDEXED
        self.mime_type = mime_type
        self.chunk_count = len(chunks)
        self.chunks = chunks
        self._touch()

    def fail(self, version: int, failure: IndexingFailure) -> None:
        """Upload `version` could not be indexed. What a search serves is not touched.

        :raises DomainValidationError: with `field` unset — `version` is not the last
            upload, or the upload is not pending.
        """
        self._require_pending("fail", version)
        self.status = DocumentStatus.FAILED
        self.failure = failure

    def _touch(self) -> None:
        """Stamp `updated_at` with now — but never earlier than it already is.

        The previous stamp may come from another process's clock, or from this one's
        before it stepped back; `updated_at >= created_at` is an invariant the storage
        enforces, and two clocks disagreeing must not make a document unsaveable.
        """
        self.updated_at = max(datetime.now(tz=UTC), self.updated_at)

    def _require_pending(self, transition: str, version: int) -> None:
        if version != self.version:
            raise DomainValidationError(
                f"Document.{transition}: upload {version} is not the last upload, "
                f"{self.version} is"
            )
        if self.status is not DocumentStatus.PENDING:
            raise DomainValidationError(
                f"Document.{transition}: the upload must be pending, it is {self.status.value}"
            )


def _validate_chunks(document_id: DocumentId, chunks: list[Chunk]) -> None:
    if not chunks:
        raise DomainValidationError("Document must have at least one chunk")
    if len(chunks) > MAX_CHUNKS_PER_DOCUMENT:
        raise ChunkCountExceededError(MAX_CHUNKS_PER_DOCUMENT)
    if any(chunk.document_id != document_id for chunk in chunks):
        raise DomainValidationError("All chunks must belong to this document")
