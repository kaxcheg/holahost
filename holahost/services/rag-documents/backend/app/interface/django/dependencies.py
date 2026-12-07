"""The Django stack's composition of the per-request object graph, over Django ORM.

Its peer is `interface/fastapi/dependencies.py`, which composes the same graph over
SQLAlchemy. The process-wide singletons are the same objects — re-exported from
`interface/http/singletons.py`, which both stacks share — and what is defined here is what
only this stack has: the unit of work on Django's connection and the ORM adapters built on
it.

Plain functions, called by a view as `dependencies.<name>()`: DRF has no dependency graph
to resolve them through. Always through the module, never imported by name, so that a test
can put a fake in a dependency's place.
"""

from __future__ import annotations

from holahost_django import DjangoUnitOfWork

from application.ports.repos import DocumentsRepoFactory
from application.ports.vector import VectorSearchFactory
from infrastructure.db.django.documents_repo import DjangoDocumentsRepo
from infrastructure.vector.django_vector_search import DjangoVectorSearch
from interface.http.singletons import get_chunker, get_embedding_model, get_parser, get_settings

__all__ = [
    "get_chunker",
    "get_documents_repo_factory",
    "get_embedding_model",
    "get_parser",
    "get_settings",
    "get_uow",
    "get_vector_search_factory",
]


def get_uow() -> DjangoUnitOfWork:
    """One per request: a view builds it once and hands the same object to the use case
    and to both adapter factories, which is what makes them share a transaction."""
    return DjangoUnitOfWork()


def get_documents_repo_factory(uow: DjangoUnitOfWork) -> DocumentsRepoFactory:
    return lambda owner: DjangoDocumentsRepo(uow, owner)


def get_vector_search_factory(uow: DjangoUnitOfWork) -> VectorSearchFactory:
    return lambda owner: DjangoVectorSearch(uow, owner)
