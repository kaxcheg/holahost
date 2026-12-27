from datetime import UTC, datetime

import pytest
from tests._support.builders import make_chunk

from domain.entities.chunk import Chunk
from domain.entities.document import MAX_CHUNKS_PER_DOCUMENT, Document
from domain.exceptions import ChunkCountExceededError, DomainValidationError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

_OWNER = OwnerSubject("user-123")
_NAME = DocumentName("Guidebook.pdf")
_MIME = MimeType("application/pdf")
_CREATED = datetime(2026, 1, 1, tzinfo=UTC)
_UPDATED = datetime(2026, 1, 2, tzinfo=UTC)
_FAILURE = IndexingFailure("EmptyDocumentError", {"min_chars": 200})


def _chunks(document_id: DocumentId, count: int = 1) -> list[Chunk]:
    return [make_chunk(document_id=document_id, index=i) for i in range(count)]


def _stored(
    *,
    id: DocumentId | None = None,
    status: DocumentStatus = DocumentStatus.INDEXED,
    failure: IndexingFailure | None = None,
    chunk_count: int = 5,
    version: int = 3,
    attempts: int = 1,
) -> Document:
    """A document as a repository returns it, in the state the test needs."""
    return Document.from_repo(
        id=id or DocumentId.new(),
        owner=_OWNER,
        name=_NAME,
        mime_type=_MIME,
        chunk_count=chunk_count,
        status=status,
        failure=failure,
        version=version,
        attempts=attempts,
        created_at=_CREATED,
        updated_at=_UPDATED,
    )


def _pending(**overrides: object) -> Document:
    return _stored(status=DocumentStatus.PENDING, **overrides)  # type: ignore[arg-type]


class TestCreate:
    def test_a_new_document_is_pending_its_first_upload(self) -> None:
        doc_id = DocumentId.new()
        doc = Document.create(id=doc_id, owner=_OWNER, name=_NAME, mime_type=_MIME)
        assert doc.id == doc_id
        assert doc.owner == _OWNER
        assert doc.name == _NAME
        assert doc.mime_type == _MIME
        assert doc.status is DocumentStatus.PENDING
        assert doc.version == 1
        assert doc.attempts == 0
        assert doc.failure is None

    def test_a_new_document_serves_nothing_yet(self) -> None:
        doc = Document.create(id=DocumentId.new(), owner=_OWNER, name=_NAME, mime_type=_MIME)
        assert doc.chunk_count == 0
        assert doc.chunks is None

    def test_a_new_document_has_matching_utc_timestamps(self) -> None:
        doc = Document.create(id=DocumentId.new(), owner=_OWNER, name=_NAME, mime_type=_MIME)
        assert doc.created_at == doc.updated_at
        assert doc.created_at.tzinfo is UTC


class TestFromRepo:
    def test_reconstructs_verbatim(self) -> None:
        doc_id = DocumentId.new()
        doc = Document.from_repo(
            id=doc_id,
            owner=_OWNER,
            name=_NAME,
            mime_type=_MIME,
            chunk_count=5,
            status=DocumentStatus.FAILED,
            failure=_FAILURE,
            version=4,
            attempts=2,
            created_at=_CREATED,
            updated_at=_UPDATED,
        )
        assert doc.id == doc_id
        assert doc.chunk_count == 5
        assert doc.status is DocumentStatus.FAILED
        assert doc.failure == _FAILURE
        assert doc.version == 4
        assert doc.attempts == 2
        assert doc.created_at == _CREATED
        assert doc.updated_at == _UPDATED
        assert doc.chunks is None


class TestSubmit:
    def test_opens_the_next_upload(self) -> None:
        doc = _stored(status=DocumentStatus.INDEXED, version=3, attempts=1)
        doc.submit()
        assert doc.status is DocumentStatus.PENDING
        assert doc.version == 4
        assert doc.attempts == 0
        assert doc.failure is None

    def test_does_not_touch_what_a_search_serves(self) -> None:
        doc = _stored(status=DocumentStatus.INDEXED, chunk_count=5)
        doc.submit()
        assert doc.chunk_count == 5
        assert doc.mime_type == _MIME
        assert doc.chunks is None

    def test_clears_the_failure_of_the_previous_upload(self) -> None:
        doc = _stored(status=DocumentStatus.FAILED, failure=_FAILURE)
        doc.submit()
        assert doc.status is DocumentStatus.PENDING
        assert doc.failure is None

    def test_supersedes_an_upload_that_is_still_pending(self) -> None:
        doc = _pending(version=2, attempts=2)
        doc.submit()
        assert doc.status is DocumentStatus.PENDING
        assert doc.version == 3
        assert doc.attempts == 0

    def test_accepting_an_upload_alone_does_not_change_updated_at(self) -> None:
        doc = _stored()
        doc.submit()
        assert doc.updated_at == _UPDATED

    def test_a_new_name_renames_at_once_and_bumps_updated_at(self) -> None:
        doc = _stored()
        new_name = DocumentName("Renamed.pdf")
        doc.submit(new_name)
        assert doc.name == new_name
        assert doc.updated_at > _UPDATED

    def test_the_same_name_is_not_a_rename(self) -> None:
        doc = _stored()
        doc.submit(_NAME)
        assert doc.name == _NAME
        assert doc.updated_at == _UPDATED


class TestATransitionOfAnUploadNamesIt:
    """`start_attempt`, `complete` and `fail` are each told which upload they are for, and
    refuse any but the last: a run that skipped its check (`is_current`) would otherwise
    count, index or fail a newer upload as its own, silently. Refused as a defect."""

    @pytest.mark.parametrize("version", [2, 4], ids=["superseded", "unknown"])
    @pytest.mark.parametrize("transition", ["start_attempt", "complete", "fail"])
    def test_of_another_upload_is_refused_and_changes_nothing(
        self, transition: str, version: int
    ) -> None:
        doc_id = DocumentId.new()
        doc = _pending(id=doc_id, version=3, attempts=1, chunk_count=5)
        arguments: dict[str, tuple[object, ...]] = {
            "start_attempt": (),
            "complete": (_MIME, _chunks(doc_id)),
            "fail": (_FAILURE,),
        }

        with pytest.raises(DomainValidationError, match="not the last upload") as exc:
            getattr(doc, transition)(version, *arguments[transition])

        assert exc.value.field is None
        assert (doc.version, doc.status, doc.attempts, doc.chunk_count, doc.failure) == (
            3,
            DocumentStatus.PENDING,
            1,
            5,
            None,
        )


class TestStartAttempt:
    def test_counts_a_start(self) -> None:
        doc = _pending(attempts=1)
        doc.start_attempt(doc.version)
        assert doc.attempts == 2
        assert doc.status is DocumentStatus.PENDING

    @pytest.mark.parametrize("status", [DocumentStatus.INDEXED, DocumentStatus.FAILED])
    def test_rejects_an_upload_that_is_not_pending(self, status: DocumentStatus) -> None:
        failure = _FAILURE if status is DocumentStatus.FAILED else None
        doc = _stored(status=status, failure=failure)
        with pytest.raises(DomainValidationError, match="pending") as exc:
            doc.start_attempt(doc.version)
        assert exc.value.field is None


class TestComplete:
    def test_the_upload_becomes_what_a_search_serves(self) -> None:
        doc_id = DocumentId.new()
        doc = _pending(id=doc_id, chunk_count=5, attempts=1)
        new_mime = MimeType("text/plain")
        new_chunks = _chunks(doc_id, 7)
        doc.complete(doc.version, mime_type=new_mime, chunks=new_chunks)
        assert doc.status is DocumentStatus.INDEXED
        assert doc.mime_type == new_mime
        assert doc.chunk_count == 7
        assert doc.chunks == new_chunks
        assert doc.failure is None
        assert doc.updated_at > _UPDATED

    def test_keeps_the_upload_s_version_and_attempts(self) -> None:
        doc_id = DocumentId.new()
        doc = _pending(id=doc_id, version=4, attempts=2)
        doc.complete(doc.version, mime_type=_MIME, chunks=_chunks(doc_id))
        assert doc.version == 4
        assert doc.attempts == 2

    def test_completes_a_first_upload(self) -> None:
        doc_id = DocumentId.new()
        doc = Document.create(id=doc_id, owner=_OWNER, name=_NAME, mime_type=_MIME)
        doc.complete(doc.version, mime_type=_MIME, chunks=_chunks(doc_id, 3))
        assert doc.status is DocumentStatus.INDEXED
        assert doc.chunk_count == 3

    def test_rejects_zero_chunks(self) -> None:
        # Structurally unreachable — a file that yields no text is refused before
        # chunking, by MIN_EXTRACTED_TEXT_CHARS. Hitting this is an internal defect.
        doc = _pending()
        with pytest.raises(DomainValidationError, match="at least one chunk") as exc:
            doc.complete(doc.version, mime_type=_MIME, chunks=[])
        assert exc.value.field is None

    def test_rejects_too_many_chunks(self) -> None:
        # The one invariant here that is the owner's to fix, hence a type of its own.
        doc_id = DocumentId.new()
        doc = _pending(id=doc_id)
        with pytest.raises(ChunkCountExceededError) as exc:
            doc.complete(
                doc.version, mime_type=_MIME, chunks=_chunks(doc_id, MAX_CHUNKS_PER_DOCUMENT + 1)
            )
        assert exc.value.field == "chunk_count"

    def test_rejects_a_chunk_belonging_to_another_document(self) -> None:
        # Internal defect: a caller passed chunks built for a different id.
        doc = _pending()
        foreign_chunk = make_chunk(document_id=DocumentId.new())
        with pytest.raises(DomainValidationError, match="belong to this document"):
            doc.complete(doc.version, mime_type=_MIME, chunks=[foreign_chunk])

    def test_a_refused_completion_changes_nothing(self) -> None:
        doc = _pending(chunk_count=5)
        with pytest.raises(DomainValidationError):
            doc.complete(doc.version, mime_type=MimeType("text/plain"), chunks=[])
        assert doc.status is DocumentStatus.PENDING
        assert doc.mime_type == _MIME
        assert doc.chunk_count == 5
        assert doc.chunks is None
        assert doc.updated_at == _UPDATED

    @pytest.mark.parametrize("status", [DocumentStatus.INDEXED, DocumentStatus.FAILED])
    def test_rejects_an_upload_that_is_not_pending(self, status: DocumentStatus) -> None:
        doc_id = DocumentId.new()
        failure = _FAILURE if status is DocumentStatus.FAILED else None
        doc = _stored(id=doc_id, status=status, failure=failure)
        with pytest.raises(DomainValidationError, match="pending") as exc:
            doc.complete(doc.version, mime_type=_MIME, chunks=_chunks(doc_id))
        assert exc.value.field is None


class TestFail:
    def test_records_why_the_upload_failed(self) -> None:
        doc = _pending()
        doc.fail(doc.version, _FAILURE)
        assert doc.status is DocumentStatus.FAILED
        assert doc.failure == _FAILURE

    def test_does_not_touch_what_a_search_serves(self) -> None:
        doc = _pending(chunk_count=5)
        doc.fail(doc.version, _FAILURE)
        assert doc.chunk_count == 5
        assert doc.mime_type == _MIME
        assert doc.chunks is None
        assert doc.updated_at == _UPDATED

    @pytest.mark.parametrize("status", [DocumentStatus.INDEXED, DocumentStatus.FAILED])
    def test_rejects_an_upload_that_is_not_pending(self, status: DocumentStatus) -> None:
        failure = _FAILURE if status is DocumentStatus.FAILED else None
        doc = _stored(status=status, failure=failure)
        with pytest.raises(DomainValidationError, match="pending") as exc:
            doc.fail(doc.version, IndexingFailure("InternalError"))
        assert exc.value.field is None


class TestUpdatedAtNeverGoesBack:
    """`updated_at` is stamped from this process's clock, and the previous stamp may have
    come from another's — the request's, where the worker's is behind it, or the same one
    before a backwards step. The schema refuses `updated_at < created_at`; a document that
    cannot be saved because two clocks disagree is not an acceptable outcome."""

    _AHEAD = datetime(2999, 1, 1, tzinfo=UTC)

    def _stamped_ahead(self, document_id: DocumentId) -> Document:
        return Document.from_repo(
            id=document_id,
            owner=_OWNER,
            name=_NAME,
            mime_type=_MIME,
            chunk_count=1,
            status=DocumentStatus.PENDING,
            failure=None,
            version=2,
            attempts=0,
            created_at=self._AHEAD,
            updated_at=self._AHEAD,
        )

    def test_complete_keeps_the_later_stamp(self) -> None:
        doc_id = DocumentId.new()
        doc = self._stamped_ahead(doc_id)
        doc.complete(doc.version, mime_type=_MIME, chunks=_chunks(doc_id))
        assert doc.updated_at == self._AHEAD

    def test_a_rename_keeps_the_later_stamp(self) -> None:
        doc = self._stamped_ahead(DocumentId.new())
        doc.submit(DocumentName("Renamed.pdf"))
        assert doc.updated_at == self._AHEAD


class TestIdentity:
    def test_equal_when_same_id_regardless_of_other_fields(self) -> None:
        doc_id = DocumentId.new()
        a = _stored(id=doc_id, chunk_count=1, version=1)
        b = _stored(id=doc_id, status=DocumentStatus.FAILED, failure=_FAILURE, chunk_count=99)
        assert a == b

    def test_not_equal_when_different_id_or_other_type(self) -> None:
        doc = _stored()
        assert doc != _stored()
        assert doc != object()

    def test_hashable_by_id(self) -> None:
        doc_id = DocumentId.new()
        a = _stored(id=doc_id)
        b = _stored(id=doc_id)
        assert hash(a) == hash(b)
        assert len({a, b}) == 1
