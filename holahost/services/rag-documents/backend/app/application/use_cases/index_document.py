"""Index one upload of a document — the worker's run over a task (spec §8.6)."""

from __future__ import annotations

import time
from collections.abc import Callable

from application.dto.indexing import IndexDocumentCmd, IndexingOutcome, IndexingResult
from application.exceptions import (
    EmptyDocumentError,
    IndexingAttemptsExhaustedError,
    IndexingTimedOutError,
    ParsedTextTooLargeError,
    TooManyChunksError,
)
from application.limits import (
    EMBEDDING_BATCH_SIZE,
    INDEXING_TIME_LIMIT_SECONDS,
    MAX_INDEXING_ATTEMPTS,
    MAX_PARSED_TEXT_LENGTH,
    MIN_EXTRACTED_TEXT_CHARS,
)
from application.ports.embedding import EmbeddingModel
from application.ports.ingestion import FileParser, TextChunker
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources, SourceFile
from application.ports.uow import UnitOfWork
from application.use_cases._indexing import is_current
from domain.entities.chunk import Chunk
from domain.entities.document import MAX_CHUNKS_PER_DOCUMENT
from domain.exceptions import ChunkCountExceededError
from domain.value_objects.chunk_index import ChunkIndex
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject


class IndexDocumentUseCase:
    """Parse, chunk and embed one upload between two transactions, and swap it in.

    Every write is preceded by the check (`is_current`), made under the document's lock:
    that check, not a lock held throughout, is what turns a late or repeated run into a
    no-op — the work between the two transactions takes minutes, and holding the document
    that long would block every replacement and deletion of it.

    `clock` is the run's own: it is asked between steps whether the run has run out of
    time. The default is the real one; a test hands in its own.
    """

    def __init__(
        self,
        *,
        parser: FileParser,
        chunker: TextChunker,
        embedder: EmbeddingModel,
        documents_repo: DocumentsRepo,
        document_sources: DocumentSources,
        owner_scope: OwnerScope,
        uow: UnitOfWork,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.parser = parser
        self.chunker = chunker
        self.embedder = embedder
        self.documents_repo = documents_repo
        self.document_sources = document_sources
        self.owner_scope = owner_scope
        self.uow = uow
        self.clock = clock

    def execute(self, cmd: IndexDocumentCmd) -> IndexingResult:
        """Run the indexing of upload `cmd.version`: `INDEXED`, or `SKIPPED` when the check
        finds the task superseded, repeated or orphaned.

        A refusal is raised with nothing written but the attempt; recording it as the
        upload's failure is the caller's (`FailIndexingUseCase`):

        :raises DocumentParseError, EmptyDocumentError, ParsedTextTooLargeError,
            TooManyChunksError: the file's refusal.
        :raises IndexingTimedOutError: the run's own time limit.
        :raises IndexingAttemptsExhaustedError: the attempt cap — raised before starting,
            with nothing counted.

        :raises StorageUnavailableError, ConcurrentUpdateError: conscious pass-through —
            the transaction was rolled back; the task is retried whole, by the broker.
        :raises DomainValidationError: conscious pass-through — an invariant broken by
            nothing a caller sent, a defect.
        :raises UnsupportedMediaTypeError: conscious pass-through from the parser — the
            request accepted this type, so here it is a defect, not the file's refusal.
        :raises EmbeddingFailedError: conscious pass-through.
        :raises IntegrityError: conscious pass-through — a defect.
        :raises RuntimeError: the upload is pending and has no file — a defect: its file is
            written by the transaction that made it pending.

        A defect is the task's to record, as `InternalError`: it repeats, so the run is not
        repeated.
        """
        owner = OwnerSubject(cmd.owner)
        document_id = DocumentId.from_str(cmd.document_id)
        version = cmd.version

        started = self._start(document_id, version, owner)
        if started is None:
            return IndexingResult(IndexingOutcome.SKIPPED)
        source, attempt = started

        # The run's clock starts once its attempt is counted.
        deadline = self.clock() + INDEXING_TIME_LIMIT_SECONDS
        chunks = self._index(document_id, source, deadline)
        outcome = self._complete(document_id, version, owner, source.mime_type, chunks)
        if outcome is IndexingOutcome.SKIPPED:
            return IndexingResult(outcome, attempt=attempt)
        return IndexingResult(outcome, attempt=attempt, chunk_count=len(chunks))

    def _start(
        self, document_id: DocumentId, version: int, owner: OwnerSubject
    ) -> tuple[SourceFile, int] | None:
        """Steps 6.1 to 6.3, one transaction: the check, the attempt cap, the attempt counted
        and the file read. Committed before the work starts, so a run killed mid-work has
        been counted. `None` when the check finds nothing to do."""
        with self.uow:
            self.owner_scope.bind(owner)
            # Waits out a request still writing this document — one still creating it
            # included — so what is read here is final.
            document = self.documents_repo.get(document_id, lock=True)
            if not is_current(document, version):
                return None
            if document.attempts >= MAX_INDEXING_ATTEMPTS:
                raise IndexingAttemptsExhaustedError(attempts=document.attempts)
            document.start_attempt(version)
            self.documents_repo.update(document)
            source = self.document_sources.get(document_id, version)
            if source is None:
                raise RuntimeError(
                    f"upload {version} of document {document_id} is pending and has no file"
                )
            return source, document.attempts

    def _index(self, document_id: DocumentId, source: SourceFile, deadline: float) -> list[Chunk]:
        """Steps 6.4 to 6.7, outside any transaction: minutes of CPU hold no connection and
        no lock. The clock is asked after each step and after each embedding batch."""
        fragments = self.parser.parse(source.content, source.mime_type)
        self._check_clock(deadline)

        total_chars = sum(len(f.text) for f in fragments)
        if total_chars < MIN_EXTRACTED_TEXT_CHARS:
            raise EmptyDocumentError(min_chars=MIN_EXTRACTED_TEXT_CHARS)
        if total_chars > MAX_PARSED_TEXT_LENGTH:
            raise ParsedTextTooLargeError(limit=MAX_PARSED_TEXT_LENGTH, actual=total_chars)

        pieces = self.chunker.split(fragments)
        self._check_clock(deadline)
        # Refused here, before anything is embedded.
        if len(pieces) > MAX_CHUNKS_PER_DOCUMENT:
            raise TooManyChunksError(limit=MAX_CHUNKS_PER_DOCUMENT, actual=len(pieces))

        chunks: list[Chunk] = []
        for start in range(0, len(pieces), EMBEDDING_BATCH_SIZE):
            batch = pieces[start : start + EMBEDDING_BATCH_SIZE]
            embeddings = self.embedder.embed_texts([piece.text for piece in batch])
            chunks.extend(
                Chunk.create(document_id, ChunkIndex(start + i), piece.text, embedding, piece.page)
                for i, (piece, embedding) in enumerate(zip(batch, embeddings, strict=True))
            )
            self._check_clock(deadline)
        return chunks

    def _complete(
        self,
        document_id: DocumentId,
        version: int,
        owner: OwnerSubject,
        mime_type: MimeType,
        chunks: list[Chunk],
    ) -> IndexingOutcome:
        """Step 6.8, a second transaction: the check again, then the chunks swapped whole,
        the upload indexed, and its file the only one left. A concurrent search sees the
        previous content until the commit."""
        with self.uow:
            self.owner_scope.bind(owner)
            document = self.documents_repo.get(document_id, lock=True)
            if not is_current(document, version):
                # A newer upload arrived, or the document was deleted, while the vectors
                # were computed: they are thrown away.
                return IndexingOutcome.SKIPPED
            try:
                document.complete(version, mime_type, chunks)
            except ChunkCountExceededError as e:
                # A backstop: `_index` refused too many chunks before embedding them. The
                # narrow type, so the entity's other invariants still surface as defects.
                raise TooManyChunksError(limit=MAX_CHUNKS_PER_DOCUMENT, actual=len(chunks)) from e
            self.documents_repo.update(document)
            self.document_sources.delete_others(document_id, version)
            return IndexingOutcome.INDEXED

    def _check_clock(self, deadline: float) -> None:
        if self.clock() > deadline:
            raise IndexingTimedOutError(limit_seconds=INDEXING_TIME_LIMIT_SECONDS)
