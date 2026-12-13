"""Tests for the test fakes themselves — for the two contracts they exist to protect:
"every repository call runs inside an explicit `with uow:`", and "every transaction is
scoped to an owner before it touches a document".

Both are falsifiable only if the fakes enforce them. A fake that returns its preset hits
whatever the scope, or that knows the owner without being told, lets a use case drop its
transaction or its `owner_scope.bind(...)` and still pass the entire unit suite — and fail
only against a real database, where an unscoped transaction sees nothing.
"""

from __future__ import annotations

import pytest
from tests._support.builders import make_document, make_embedding
from tests._support.fakes import (
    FakeDocumentsRepo,
    FakeOwnerScope,
    FakeUnitOfWork,
    FakeVectorSearch,
)

from application.ports.vector import SearchHit, SimilarityScore
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber

_OWNER = OwnerSubject("user-123")
_OTHER_OWNER = OwnerSubject("user-999")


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
