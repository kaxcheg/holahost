"""Tests for IndexDocumentUseCase — the worker's run over one upload (spec §8.6).

One test per branch of "the check" — is this upload still the document's last, and still
pending? — and one per way a run ends. A run that ends in a refusal raises it with nothing
written: recording it is `FailIndexingUseCase`'s, called by the task.
"""

from __future__ import annotations

import pytest
from tests._support.builders import make_document, make_embedding
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeEmbeddingModel,
    FakeFileParser,
    FakeOwnerScope,
    FakeTextChunker,
    FakeUnitOfWork,
)

from application.dto.indexing import IndexDocumentCmd, IndexingOutcome
from application.exceptions import (
    ApplicationError,
    DocumentParseError,
    EmptyDocumentError,
    IndexingAttemptsExhaustedError,
    IndexingTimedOutError,
    ParsedTextTooLargeError,
    TooManyChunksError,
    UnsupportedMediaTypeError,
)
from application.limits import (
    EMBEDDING_BATCH_SIZE,
    INDEXING_TIME_LIMIT_SECONDS,
    MAX_INDEXING_ATTEMPTS,
    MAX_PARSED_TEXT_LENGTH,
    MIN_EXTRACTED_TEXT_CHARS,
)
from application.ports.exceptions import (
    ConcurrentUpdateError,
    EmbeddingFailedError,
    StorageUnavailableError,
)
from application.ports.ingestion import TextFragment
from application.ports.sources import SourceFile
from application.use_cases.index_document import IndexDocumentUseCase
from domain.entities.document import MAX_CHUNKS_PER_DOCUMENT, Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.embedding import Embedding
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber

_OWNER = OwnerSubject("user-123")
_SERVED = SourceFile(MimeType("text/plain"), b"served")
_UPLOAD = SourceFile(MimeType("text/markdown"), b"# the upload")
_TEXT = [TextFragment(text="x" * 250, page=PageNumber(1))]


class _Clock:
    """The run's clock, moved by the test."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _pieces(count: int) -> list[TextFragment]:
    return [TextFragment(text=f"piece {i}", page=PageNumber(1)) for i in range(count)]


def _pending(*, version: int = 1, chunk_count: int = 0, attempts: int = 0) -> Document:
    """A document whose upload `version` is pending — the first one, or a replacement of
    content that was served."""
    return make_document(
        chunk_count=chunk_count,
        mime_type="text/plain",
        status=DocumentStatus.PENDING,
        version=version,
        attempts=attempts,
    )


def _sources_holding(
    document_id: DocumentId, *files: tuple[int, SourceFile]
) -> FakeDocumentSources:
    sources = FakeDocumentSources()
    for version, source in files:
        sources.seed(document_id, version, source, owner=_OWNER)
    return sources


def _cmd(document: Document, version: int | None = None) -> IndexDocumentCmd:
    return IndexDocumentCmd(
        document_id=str(document.id),
        version=document.version if version is None else version,
        owner="user-123",
    )


def _uc(
    documents_repo: FakeDocumentsRepo,
    document_sources: FakeDocumentSources,
    *,
    parser: FakeFileParser | None = None,
    chunker: FakeTextChunker | None = None,
    embedder: FakeEmbeddingModel | None = None,
    owner_scope: FakeOwnerScope | None = None,
    uow: FakeUnitOfWork | None = None,
    clock: _Clock | None = None,
) -> IndexDocumentUseCase:
    return IndexDocumentUseCase(
        parser=parser or FakeFileParser(_TEXT),
        chunker=chunker or FakeTextChunker(),
        embedder=embedder or FakeEmbeddingModel(make_embedding()),
        documents_repo=documents_repo,
        document_sources=document_sources,
        owner_scope=owner_scope or FakeOwnerScope(),
        uow=uow or FakeUnitOfWork(),
        clock=clock or _Clock(),
    )


def _stored(documents_repo: FakeDocumentsRepo, document: Document) -> Document:
    with FakeUnitOfWork():
        FakeOwnerScope().bind(_OWNER)
        stored = documents_repo.get(document.id)
    assert stored is not None
    return stored


class TestAPendingUploadIsIndexed:
    def test_its_chunks_and_format_become_what_search_serves(self) -> None:
        document = _pending()
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, (1, _UPLOAD))

        result = _uc(documents_repo, sources, chunker=FakeTextChunker(_pieces(3))).execute(
            _cmd(document)
        )

        assert result.outcome is IndexingOutcome.INDEXED
        assert result.attempt == 1
        assert result.chunk_count == 3
        stored = _stored(documents_repo, document)
        assert stored.status is DocumentStatus.INDEXED
        assert stored.chunk_count == 3
        assert stored.mime_type == MimeType("text/markdown")
        assert stored.updated_at >= document.updated_at
        (written,) = [d for d in documents_repo.updated if d.chunks is not None]
        assert [chunk.index.value for chunk in written.chunks or []] == [0, 1, 2]

    def test_its_file_is_the_only_one_left(self) -> None:
        document = _pending(version=2, chunk_count=5)
        sources = _sources_holding(document.id, (1, _SERVED), (2, _UPLOAD))

        _uc(FakeDocumentsRepo([document]), sources).execute(_cmd(document))

        assert sources.files == {(document.id, 2): _UPLOAD}

    def test_the_attempt_is_committed_before_the_work_starts(self) -> None:
        document = _pending()
        documents_repo = FakeDocumentsRepo([document])
        uow = FakeUnitOfWork()
        owner_scope = FakeOwnerScope()

        _uc(
            documents_repo,
            _sources_holding(document.id, (1, _UPLOAD)),
            uow=uow,
            owner_scope=owner_scope,
        ).execute(_cmd(document))

        counted, indexed = documents_repo.updated
        assert (counted.status, counted.attempts, counted.chunks) == (
            DocumentStatus.PENDING,
            1,
            None,
        )
        assert indexed.status is DocumentStatus.INDEXED
        # Two transactions, each scoped for itself: the parse and the embedding run
        # between them, holding no connection and no lock.
        assert uow.commits == 2
        assert owner_scope.bound == [_OWNER] * 2

    def test_the_embedder_is_called_a_batch_at_a_time(self) -> None:
        document = _pending()
        embedder = FakeEmbeddingModel(make_embedding())

        result = _uc(
            FakeDocumentsRepo([document]),
            _sources_holding(document.id, (1, _UPLOAD)),
            chunker=FakeTextChunker(_pieces(EMBEDDING_BATCH_SIZE + 1)),
            embedder=embedder,
        ).execute(_cmd(document))

        assert embedder.calls == 2
        assert result.chunk_count == EMBEDDING_BATCH_SIZE + 1


class TestTheCheckFindsNothingToDo:
    """Whatever it finds instead of "the last upload, still pending", the run is skipped
    and writes nothing."""

    def test_no_document_the_upload_was_rolled_back_or_the_document_deleted(self) -> None:
        document = _pending()
        parser = FakeFileParser(_TEXT)

        result = _uc(FakeDocumentsRepo(), FakeDocumentSources(), parser=parser).execute(
            _cmd(document)
        )

        assert result.outcome is IndexingOutcome.SKIPPED
        assert result.attempt is None
        assert parser.calls == 0

    def test_a_version_behind_the_task_s_a_replacement_rolled_back_after_publishing(
        self,
    ) -> None:
        document = _pending(version=2)
        documents_repo = FakeDocumentsRepo([document])

        result = _uc(documents_repo, _sources_holding(document.id, (2, _UPLOAD))).execute(
            _cmd(document, version=3)
        )

        assert result.outcome is IndexingOutcome.SKIPPED
        assert documents_repo.updated == []

    def test_a_version_ahead_of_the_task_s_the_upload_was_superseded(self) -> None:
        document = _pending(version=2)
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, (2, _UPLOAD))

        result = _uc(documents_repo, sources).execute(_cmd(document, version=1))

        assert result.outcome is IndexingOutcome.SKIPPED
        assert documents_repo.updated == []
        assert sources.files == {(document.id, 2): _UPLOAD}

    @pytest.mark.parametrize("status", [DocumentStatus.INDEXED, DocumentStatus.FAILED])
    def test_a_finished_upload_the_task_is_a_repeat(self, status: DocumentStatus) -> None:
        failure = IndexingFailure("DocumentParseError") if status is DocumentStatus.FAILED else None
        document = make_document(chunk_count=1, status=status, failure=failure, version=1)
        documents_repo = FakeDocumentsRepo([document])

        result = _uc(documents_repo, _sources_holding(document.id, (1, _SERVED))).execute(
            _cmd(document)
        )

        assert result.outcome is IndexingOutcome.SKIPPED
        assert documents_repo.updated == []

    def test_a_newer_upload_arrived_while_the_vectors_were_computed(self) -> None:
        document = _pending()
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, (1, _UPLOAD))

        class _ReplacedMeanwhile(FakeEmbeddingModel):
            def embed_texts(self, texts: list[str]) -> list[Embedding]:
                with FakeUnitOfWork():
                    FakeOwnerScope().bind(_OWNER)
                    newer = documents_repo.get(document.id, lock=True)
                    assert newer is not None
                    newer.submit()
                    documents_repo.update(newer)
                return super().embed_texts(texts)

        result = _uc(
            documents_repo, sources, embedder=_ReplacedMeanwhile(make_embedding())
        ).execute(_cmd(document))

        # The vectors are thrown away; the newer upload is the one left pending.
        assert result.outcome is IndexingOutcome.SKIPPED
        assert result.attempt == 1
        stored = _stored(documents_repo, document)
        assert (stored.version, stored.status) == (2, DocumentStatus.PENDING)
        assert all(d.chunks is None for d in documents_repo.updated)


class TestTheAttemptCap:
    def test_a_run_past_it_is_refused_without_starting(self) -> None:
        document = _pending(attempts=MAX_INDEXING_ATTEMPTS)
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, (1, _UPLOAD))
        parser = FakeFileParser(_TEXT)

        with pytest.raises(IndexingAttemptsExhaustedError) as refused:
            _uc(documents_repo, sources, parser=parser).execute(_cmd(document))

        assert refused.value.details_dict() == {"attempts": MAX_INDEXING_ATTEMPTS}
        assert parser.calls == 0
        # Nothing counted and nothing recorded: the refusal is the caller's to record.
        assert documents_repo.updated == []
        assert sources.versions(document.id) == [1]

    def test_a_run_under_it_starts(self) -> None:
        document = _pending(attempts=MAX_INDEXING_ATTEMPTS - 1)

        result = _uc(
            FakeDocumentsRepo([document]), _sources_holding(document.id, (1, _UPLOAD))
        ).execute(_cmd(document))

        assert result.outcome is IndexingOutcome.INDEXED
        assert result.attempt == MAX_INDEXING_ATTEMPTS


class TestARefusalOfTheFile:
    """Raised with its identity and `details` as they are, after the attempt was counted
    and before anything else is written; the run is not repeated — the same file gives the
    same refusal."""

    @pytest.mark.parametrize(
        ("parser", "chunker", "refusal", "details"),
        [
            (FakeFileParser(error=DocumentParseError()), FakeTextChunker(), DocumentParseError, {}),
            (
                FakeFileParser([TextFragment(text="short", page=PageNumber(1))]),
                FakeTextChunker(),
                EmptyDocumentError,
                {"min_chars": MIN_EXTRACTED_TEXT_CHARS},
            ),
            (
                FakeFileParser(
                    [TextFragment(text="x" * (MAX_PARSED_TEXT_LENGTH + 1), page=PageNumber(1))]
                ),
                FakeTextChunker(),
                ParsedTextTooLargeError,
                {"limit": MAX_PARSED_TEXT_LENGTH, "actual": MAX_PARSED_TEXT_LENGTH + 1},
            ),
            (
                FakeFileParser(_TEXT),
                FakeTextChunker(_pieces(MAX_CHUNKS_PER_DOCUMENT + 1)),
                TooManyChunksError,
                {"limit": MAX_CHUNKS_PER_DOCUMENT, "actual": MAX_CHUNKS_PER_DOCUMENT + 1},
            ),
        ],
        ids=["parse", "empty", "text-too-large", "too-many-chunks"],
    )
    def test_is_raised_with_only_the_attempt_written(
        self,
        parser: FakeFileParser,
        chunker: FakeTextChunker,
        refusal: type[ApplicationError],
        details: dict[str, object],
    ) -> None:
        document = _pending(version=2, chunk_count=4)
        documents_repo = FakeDocumentsRepo([document])
        sources = _sources_holding(document.id, (1, _SERVED), (2, _UPLOAD))
        embedder = FakeEmbeddingModel(make_embedding())

        with pytest.raises(refusal) as raised:
            _uc(documents_repo, sources, parser=parser, chunker=chunker, embedder=embedder).execute(
                _cmd(document)
            )

        assert raised.value.details_dict() == details
        assert embedder.calls == 0  # refused before anything is embedded
        stored = _stored(documents_repo, document)
        assert (stored.status, stored.attempts) == (DocumentStatus.PENDING, 1)
        assert sources.versions(document.id) == [1, 2]


class TestTheRunSOwnClock:
    def test_running_out_inside_the_embedding_is_refused(self) -> None:
        document = _pending()
        documents_repo = FakeDocumentsRepo([document])
        clock = _Clock()

        class _SlowEmbedder(FakeEmbeddingModel):
            def embed_texts(self, texts: list[str]) -> list[Embedding]:
                clock.now += INDEXING_TIME_LIMIT_SECONDS + 1
                return super().embed_texts(texts)

        embedder = _SlowEmbedder(make_embedding())

        with pytest.raises(IndexingTimedOutError) as refused:
            _uc(
                documents_repo,
                _sources_holding(document.id, (1, _UPLOAD)),
                chunker=FakeTextChunker(_pieces(EMBEDDING_BATCH_SIZE + 1)),
                embedder=embedder,
                clock=clock,
            ).execute(_cmd(document))

        # Checked between batches: the first one crossed the limit, the second never ran.
        assert embedder.calls == 1
        assert refused.value.details_dict() == {"limit_seconds": INDEXING_TIME_LIMIT_SECONDS}
        assert _stored(documents_repo, document).status is DocumentStatus.PENDING

    def test_starts_once_the_attempt_is_counted(self) -> None:
        # Waiting for the database before the first transaction is not the run's time.
        document = _pending()
        clock = _Clock()

        class _SlowToCount(FakeDocumentsRepo):
            def update(self, document: Document) -> None:
                clock.now += INDEXING_TIME_LIMIT_SECONDS * 2
                super().update(document)

        result = _uc(
            _SlowToCount([document]),
            _sources_holding(document.id, (1, _UPLOAD)),
            clock=clock,
        ).execute(_cmd(document))

        assert result.outcome is IndexingOutcome.INDEXED


@pytest.mark.parametrize("away", [StorageUnavailableError, ConcurrentUpdateError])
class TestADatabaseThatIsAway:
    """Passed through, not waited out: the task is retried whole by the broker, and what
    the failed transaction would have written is not there."""

    def test_at_the_start_nothing_is_counted(self, away: type[Exception]) -> None:
        document = _pending()

        class _Away(FakeDocumentsRepo):
            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                raise away

        documents_repo = _Away([document])
        parser = FakeFileParser(_TEXT)

        with pytest.raises(away):
            _uc(documents_repo, _sources_holding(document.id, (1, _UPLOAD)), parser=parser).execute(
                _cmd(document)
            )

        assert parser.calls == 0
        assert documents_repo.updated == []

    def test_for_the_swap_the_attempt_stays_counted(self, away: type[Exception]) -> None:
        document = _pending()

        class _AwayForTheSwap(FakeDocumentsRepo):
            def __init__(self) -> None:
                super().__init__([document])
                self.locked_gets = 0

            def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
                if lock:
                    self.locked_gets += 1
                    if self.locked_gets == 2:
                        raise away
                return super().get(document_id, lock=lock)

        documents_repo = _AwayForTheSwap()

        with pytest.raises(away):
            _uc(documents_repo, _sources_holding(document.id, (1, _UPLOAD))).execute(_cmd(document))

        stored = _stored(documents_repo, document)
        assert (stored.status, stored.attempts, stored.chunk_count) == (
            DocumentStatus.PENDING,
            1,
            0,
        )


class TestWhatTheRunCannotRecordItself:
    """Let through to the task, which records it as `InternalError`: a defect repeats."""

    def test_a_pending_upload_with_no_file(self) -> None:
        document = _pending()

        with pytest.raises(Exception, match="no file"):
            _uc(FakeDocumentsRepo([document]), FakeDocumentSources()).execute(_cmd(document))

    def test_a_type_the_request_accepted_and_the_parser_refuses(self) -> None:
        document = _pending()
        parser = FakeFileParser(error=UnsupportedMediaTypeError(allowed=("text/plain",)))

        with pytest.raises(UnsupportedMediaTypeError):
            _uc(
                FakeDocumentsRepo([document]),
                _sources_holding(document.id, (1, _UPLOAD)),
                parser=parser,
            ).execute(_cmd(document))

    def test_an_embedder_failure(self) -> None:
        document = _pending()

        class _Broken(FakeEmbeddingModel):
            def embed_texts(self, texts: list[str]) -> list[Embedding]:
                raise EmbeddingFailedError

        with pytest.raises(EmbeddingFailedError):
            _uc(
                FakeDocumentsRepo([document]),
                _sources_holding(document.id, (1, _UPLOAD)),
                embedder=_Broken(make_embedding()),
            ).execute(_cmd(document))
