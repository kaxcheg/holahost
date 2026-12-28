"""Tests for the test fakes themselves — for the three contracts they exist to protect:
"every repository call runs inside an explicit `with uow:`", "every transaction is
scoped to an owner before it touches a document", and "a document is written only by a
transaction that holds its lock".

Both are falsifiable only if the fakes enforce them. A fake that returns its preset hits
whatever the scope, or that knows the owner without being told, lets a use case drop its
transaction or its `owner_scope.bind(...)` and still pass the entire unit suite — and fail
only against a real database, where an unscoped transaction sees nothing.
"""

from __future__ import annotations

import pytest
from tests._support.builders import make_document, make_document_with_chunks, make_embedding
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeIndexingQueue,
    FakeOwnerScope,
    FakeUnitOfWork,
    FakeVectorSearch,
)

from application.exceptions import IndexingUnavailableError
from application.ports.exceptions import IntegrityError
from application.ports.sources import SourceFile
from application.ports.vector import SearchHit, SimilarityScore
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber

_OWNER = OwnerSubject("user-123")
_OTHER_OWNER = OwnerSubject("user-999")
_SOURCE = SourceFile(MimeType("application/pdf"), b"pdf-bytes")


def _hold(document_id: DocumentId) -> None:
    """Take the document's lock in the open transaction, as a use case does before it
    touches the document's files — whether or not the document is there to read."""
    FakeDocumentsRepo().get(document_id, lock=True)


def _hit() -> SearchHit:
    return SearchHit(
        chunk_id=ChunkId.new(),
        text="Check-in from 15:00",
        page=PageNumber(1),
        score=SimilarityScore(0.7),
    )


class TestCallsMustRunInsideATransaction:
    def test_repository_read_outside_a_unit_of_work_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            repo.get(document.id)

    def test_repository_write_outside_a_unit_of_work_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))

        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            FakeDocumentsRepo().add(document)

    def test_vector_search_outside_a_unit_of_work_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))

        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            FakeVectorSearch([_hit()]).top_k(document.id, make_embedding(), 5, 0.3)

    def test_binding_an_owner_outside_a_unit_of_work_fails(self) -> None:
        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            FakeOwnerScope().bind(_OWNER)

    def test_inside_one_it_passes(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            assert repo.get(document.id) == document

    def test_the_open_marker_is_released_even_when_the_body_raises(self) -> None:
        uow = FakeUnitOfWork()
        with pytest.raises(RuntimeError), uow:
            raise RuntimeError("boom")

        assert (uow.commits, uow.rollbacks) == (0, 1)
        assert not FakeUnitOfWork.any_open()


class TestATransactionMustBeScopedToAnOwner:
    def test_a_repository_call_in_an_unscoped_transaction_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork(), pytest.raises(AssertionError, match="no owner was bound"):
            repo.get(document.id)

    def test_a_vector_search_in_an_unscoped_transaction_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))

        with FakeUnitOfWork(), pytest.raises(AssertionError, match="no owner was bound"):
            FakeVectorSearch([_hit()]).top_k(document.id, make_embedding(), 5, 0.3)

    def test_the_scope_ends_with_its_transaction(self) -> None:
        """What makes a use case bind again in a second transaction, or in a retried one:
        the first one's scope is not there to lean on."""
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
        with FakeUnitOfWork(), pytest.raises(AssertionError, match="no owner was bound"):
            repo.get(document.id)

    def test_the_scope_ends_with_a_transaction_that_was_rolled_back(self) -> None:
        with pytest.raises(RuntimeError), FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            raise RuntimeError("boom")

        assert FakeUnitOfWork.scoped_owner() is None

    def test_every_binding_is_recorded_in_order(self) -> None:
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
        with FakeUnitOfWork():
            scope.bind(_OTHER_OWNER)

        assert scope.bound == [_OWNER, _OTHER_OWNER]


class TestAWriteHoldsTheDocument:
    """The third rule: a document is written — `update`, `delete`, any call on its files —
    only in a transaction that holds its lock, taken by `get(..., lock=True)` or by `add`.

    The lock has to cover the read a write is decided on, so it is the reader's to take,
    and nothing in the adapters checks it. A fake that took any order would let a use case
    decide on an unlocked read and pass the whole unit suite: against a real database two
    such requests both read version 1, and the second write undoes the first.
    """

    def test_an_update_after_an_unlocked_read_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            read = repo.get(document.id)
            assert read is not None
            with pytest.raises(AssertionError, match="lock this transaction does not hold"):
                repo.update(read)

    def test_a_delete_after_an_unlocked_read_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            repo.get(document.id)
            with pytest.raises(AssertionError, match="lock this transaction does not hold"):
                repo.delete(document.id)

    def test_a_call_on_a_document_s_files_without_its_lock_fails(self) -> None:
        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            with pytest.raises(AssertionError, match="lock this transaction does not hold"):
                FakeDocumentSources().put(DocumentId.new(), 1, _SOURCE)

    def test_after_a_locking_read_every_write_passes(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])
        sources = FakeDocumentSources()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            held = repo.get(document.id, lock=True)
            assert held is not None
            repo.update(held)
            sources.put(document.id, 1, _SOURCE)
            repo.delete(document.id)

    def test_add_holds_the_document_it_creates(self) -> None:
        document = make_document(owner=str(_OWNER.value))

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            FakeDocumentsRepo().add(document)
            FakeDocumentSources().put(document.id, 1, _SOURCE)

    def test_the_lock_ends_with_its_transaction(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
            repo.get(document.id, lock=True)
        with FakeUnitOfWork():
            scope.bind(_OWNER)
            with pytest.raises(AssertionError, match="lock this transaction does not hold"):
                repo.update(document)


class TestATransactionWithoutALockReadsOnce:
    """The fourth rule: a transaction that holds no document's lock makes one read. Under
    READ COMMITTED each statement sees a snapshot of its own, so a second read can see a
    commit the first did not — after the lock nothing it reads can change, and one read has
    nothing to disagree with. A use case that accepts the difference says so: its
    transaction is opened with the reads it accepts (`FakeUnitOfWork(unlocked_reads=…)`).
    """

    def test_a_second_read_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            repo.get(document.id)
            with pytest.raises(AssertionError, match="second read without a lock"):
                repo.get(document.id)

    def test_a_read_then_a_vector_search_fails(self) -> None:
        document = make_document(owner=str(_OWNER.value))

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            FakeDocumentsRepo([document]).get(document.id)
            with pytest.raises(AssertionError, match="second read without a lock"):
                FakeVectorSearch([_hit()]).top_k(document.id, make_embedding(), 5, 0.3)

    def test_reads_after_a_lock_are_not_counted(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            repo.get(document.id, lock=True)
            repo.get(document.id)
            repo.get(document.id)

    def test_a_transaction_may_accept_more_reads_and_no_more(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork(unlocked_reads=2):
            FakeOwnerScope().bind(_OWNER)
            repo.get(document.id)
            FakeVectorSearch([_hit()]).top_k(document.id, make_embedding(), 5, 0.3)
            with pytest.raises(AssertionError, match="second read without a lock"):
                repo.get(document.id)

    def test_the_count_ends_with_its_transaction(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
            repo.get(document.id)
        with FakeUnitOfWork():
            scope.bind(_OWNER)
            repo.get(document.id)


class TestAReadIsACopy:
    def test_changing_what_a_read_returned_does_not_change_what_is_stored(self) -> None:
        """What a rolled-back transaction did to the document it read is gone, as it is
        with a real database: only `update()` stores a change. A fake handing out its own
        stored object would let a retried use case start from its first attempt's edits."""
        document = make_document(owner=str(_OWNER.value), version=1)
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            fetched = repo.get(document.id, lock=True)
            assert fetched is not None
            fetched.submit()
        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            refetched = repo.get(document.id)

        assert refetched is not None
        assert refetched.version == 1

    def test_a_read_carries_no_chunks(self) -> None:
        document = make_document_with_chunks(owner=str(_OWNER.value), chunk_count=2)
        repo = FakeDocumentsRepo()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            repo.add(document)
            fetched = repo.get(document.id)

        assert fetched is not None
        assert fetched.chunk_count == 2
        assert fetched.chunks is None  # as a real read: the count, never the contents


class TestOwnerScoping:
    def test_another_owner_s_document_is_indistinguishable_from_a_missing_one(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        repo = FakeDocumentsRepo([document])

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OTHER_OWNER)
            # Exactly as the real adapters answer under row-level security.
            assert repo.get(document.id) is None

    def test_vector_search_serves_no_hits_to_another_owner(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        search = FakeVectorSearch([_hit()], owner=_OWNER)
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
            assert len(search.top_k(document.id, make_embedding(), 5, 0.3)) == 1
        with FakeUnitOfWork():
            scope.bind(_OTHER_OWNER)
            assert search.top_k(document.id, make_embedding(), 5, 0.3) == []

    def test_vector_search_records_what_it_was_asked_for(self) -> None:
        document = make_document(owner=str(_OWNER.value))
        search = FakeVectorSearch()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            search.top_k(document.id, make_embedding(), 11, 0.99)

        assert search.calls == [(document.id, 11, 0.99)]


class TestFakeDocumentSources:
    """The stored files obey the same three rules as the repository, and one of their own:
    a file is addressed by the document *and* the upload's version."""

    def test_a_call_outside_a_unit_of_work_fails(self) -> None:
        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            FakeDocumentSources().get(DocumentId.new(), 1)

    def test_a_call_in_an_unscoped_transaction_fails(self) -> None:
        with FakeUnitOfWork(), pytest.raises(AssertionError, match="no owner was bound"):
            FakeDocumentSources().put(DocumentId.new(), 1, _SOURCE)

    def test_a_seeded_file_is_there_to_read(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()
        sources.seed(document_id, 1, _SOURCE, owner=_OWNER)

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            assert sources.get(document_id, 1) == _SOURCE

    def test_returns_the_file_of_exactly_that_upload(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()
        newer = SourceFile(MimeType("text/plain"), b"newer")

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            sources.put(document_id, 1, _SOURCE)
            sources.put(document_id, 2, newer)

            assert sources.get(document_id, 1) == _SOURCE
            assert sources.get(document_id, 2) == newer
            assert sources.get(document_id, 3) is None

    def test_another_owner_s_file_is_indistinguishable_from_a_missing_one(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()
        scope = FakeOwnerScope()

        with FakeUnitOfWork():
            scope.bind(_OWNER)
            _hold(document_id)
            sources.put(document_id, 1, _SOURCE)
        with FakeUnitOfWork():
            scope.bind(_OTHER_OWNER)
            _hold(document_id)
            assert sources.get(document_id, 1) is None

    def test_a_second_file_for_the_same_upload_is_refused(self) -> None:
        # As the table's primary key refuses it for the real adapters — a fake that
        # overwrote would let a use case store an upload's file twice and never notice.
        sources = FakeDocumentSources()
        document_id = DocumentId.new()

        with FakeUnitOfWork(), pytest.raises(IntegrityError):
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            sources.put(document_id, 1, _SOURCE)
            sources.put(document_id, 1, _SOURCE)

    def test_delete_removes_one_upload_s_file(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            sources.put(document_id, 1, _SOURCE)
            sources.put(document_id, 2, _SOURCE)
            sources.delete(document_id, 2)

        assert sources.versions(document_id) == [1]

    def test_deleting_what_is_not_there_is_not_a_refusal(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            sources.delete(document_id, 1)
            sources.delete_others(document_id, 1)

    def test_delete_others_leaves_only_the_named_upload_s_file(self) -> None:
        sources = FakeDocumentSources()
        document_id = DocumentId.new()
        another_document_id = DocumentId.new()

        with FakeUnitOfWork():
            FakeOwnerScope().bind(_OWNER)
            _hold(document_id)
            _hold(another_document_id)
            sources.put(document_id, 1, _SOURCE)
            sources.put(document_id, 2, _SOURCE)
            sources.put(another_document_id, 1, _SOURCE)
            sources.delete_others(document_id, 2)

        assert sources.versions(document_id) == [2]
        assert sources.versions(another_document_id) == [1]


class TestFakeIndexingQueue:
    """A task is published inside the transaction that makes its upload pending — a fake
    that took one anywhere would let a use case publish after its commit, the gap the
    design exists to close, and pass the whole unit suite."""

    def test_a_publish_outside_a_unit_of_work_fails(self) -> None:
        with pytest.raises(AssertionError, match="outside an open UnitOfWork"):
            FakeIndexingQueue().enqueue(DocumentId.new(), 1, _OWNER)

    def test_records_each_task_s_three_values(self) -> None:
        queue = FakeIndexingQueue()
        document_id = DocumentId.new()

        with FakeUnitOfWork():
            queue.enqueue(document_id, 2, _OWNER)

        assert queue.tasks == [(document_id, 2, _OWNER)]

    def test_an_unavailable_queue_refuses_and_holds_nothing(self) -> None:
        queue = FakeIndexingQueue(unavailable=True)

        with FakeUnitOfWork(), pytest.raises(IndexingUnavailableError):
            queue.enqueue(DocumentId.new(), 1, _OWNER)

        assert queue.tasks == []

    def test_a_task_outlives_the_transaction_that_rolled_back_after_it(self) -> None:
        # As the broker does: what it confirmed, it holds — the worker drops the task.
        queue = FakeIndexingQueue()

        with pytest.raises(RuntimeError), FakeUnitOfWork():
            queue.enqueue(DocumentId.new(), 1, _OWNER)
            raise RuntimeError("the commit failed")

        assert len(queue.tasks) == 1
