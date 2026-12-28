"""`DjangoVectorSearch` against a real pgvector — the same cases as
`test_sqlalchemy_vector_search.py` holds the SQLAlchemy adapter to.

The adapters are imported inside fixtures: they import the ORM's models, which exist only
once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from tests._support.db import AsOwner, owner_transaction

from domain.entities.chunk import Chunk
from domain.entities.document import Document
from domain.value_objects.chunk_index import ChunkIndex
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.embedding import EMBEDDING_DIM, Embedding
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject
from domain.value_objects.page_number import PageNumber

if TYPE_CHECKING:
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo
    from infrastructure.vector.django_vector_search import DjangoVectorSearch

pytestmark = pytest.mark.integration

_OWNER = "user-1"


@pytest.fixture
def uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    del django_app  # depended on for what it sets up, not for the application
    return DjangoUnitOfWork()


@pytest.fixture
def as_owner(uow: DjangoUnitOfWork) -> AsOwner:
    """Shadows the suite's SQLAlchemy `as_owner`, as `uow` above does."""
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    scope = DjangoOwnerScope(uow)
    return lambda owner: owner_transaction(uow, scope, owner)


@pytest.fixture
def documents_repo(django_app: ASGIApp) -> DjangoDocumentsRepo:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo()


@pytest.fixture
def search(django_app: ASGIApp) -> DjangoVectorSearch:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.vector.django_vector_search import DjangoVectorSearch

    return DjangoVectorSearch()


def _unit_vector(hot_index: int) -> Embedding:
    vector = [0.0] * EMBEDDING_DIM
    vector[hot_index] = 1.0
    return Embedding(tuple(vector))


def _document(fragments: list[tuple[str, Embedding]], *, page: int | None = 1) -> Document:
    document_id = DocumentId.new()
    chunks = [
        Chunk.create(
            document_id=document_id,
            index=ChunkIndex(i),
            text=text,
            embedding=embedding,
            page=PageNumber(page),
        )
        for i, (text, embedding) in enumerate(fragments)
    ]
    mime_type = MimeType("application/pdf")
    document = Document.create(
        id=document_id,
        owner=OwnerSubject(_OWNER),
        name=DocumentName("Doc.pdf"),
        mime_type=mime_type,
    )
    document.complete(document.version, mime_type, chunks)  # indexed, with these to search
    return document


def test_returns_hits_above_threshold_sorted_desc(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    # Two orthogonal unit vectors -> cosine similarity to the query is exactly 1.0 for
    # the matching chunk and 0.0 for the other, so sort order is unambiguous.
    document = _document([("close", _unit_vector(0)), ("far", _unit_vector(1))])
    with as_owner(_OWNER):
        documents_repo.add(document)
    with as_owner(_OWNER):
        hits = search.top_k(document.id, _unit_vector(0), k=5, threshold=-1.0)
    assert [h.text for h in hits] == ["close", "far"]
    assert hits[0].score.value == pytest.approx(1.0)
    assert hits[1].score.value == pytest.approx(0.0)
    assert hits[0].chunk_id == document.chunks[0].id  # type: ignore[index]
    assert hits[0].page == PageNumber(1)


def test_a_pageless_chunk_comes_back_pageless(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    document = _document([("no page", _unit_vector(0))], page=None)
    with as_owner(_OWNER):
        documents_repo.add(document)
    with as_owner(_OWNER):
        hits = search.top_k(document.id, _unit_vector(0), k=5, threshold=-1.0)
    assert hits[0].page == PageNumber(None)


def test_empty_result_when_nothing_meets_threshold(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    document = _document([("chunk text", _unit_vector(0))])
    with as_owner(_OWNER):
        documents_repo.add(document)
    with as_owner(_OWNER):
        hits = search.top_k(document.id, _unit_vector(1), k=5, threshold=0.99)
    assert hits == []


def test_respects_k_cap(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    document = _document([(f"chunk {i}", _unit_vector(0)) for i in range(3)])
    with as_owner(_OWNER):
        documents_repo.add(document)
    with as_owner(_OWNER):
        hits = search.top_k(document.id, _unit_vector(0), k=2, threshold=-1.0)
    assert len(hits) == 2


def test_scoped_to_document_id(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    doc_a = _document([("a", _unit_vector(0))])
    doc_b = _document([("b", _unit_vector(0))])
    with as_owner(_OWNER):
        documents_repo.add(doc_a)
        documents_repo.add(doc_b)
    with as_owner(_OWNER):
        hits = search.top_k(doc_a.id, _unit_vector(0), k=5, threshold=-1.0)
    assert len(hits) == 1
    assert hits[0].text == "a"


def test_search_for_wrong_owner_returns_no_hits(
    documents_repo: DjangoDocumentsRepo, search: DjangoVectorSearch, as_owner: AsOwner
) -> None:
    """Proves VectorSearch is RLS-scoped too, not just DocumentsRepo — a search in a
    transaction scoped to a different owner sees nothing, even though the chunks genuinely
    exist and would otherwise match."""
    document = _document([("secret", _unit_vector(0))])
    with as_owner(_OWNER):
        documents_repo.add(document)

    with as_owner("someone-else"):
        hits = search.top_k(document.id, _unit_vector(0), k=5, threshold=-1.0)
    assert hits == []
