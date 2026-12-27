"""The Django stack's composition of the per-request object graph, over Django ORM.

Its peer is `interface/fastapi/dependencies.py`, which composes the same graph over
SQLAlchemy. The process-wide singletons are the same objects — re-exported from
`interface/singletons.py` and `interface/http/singletons.py`, which both stacks share — and
what is defined here is what only this stack has: the unit of work on Django's connection and
the ORM adapters.

Plain functions, called by a view as `dependencies.<name>()`: DRF has no dependency graph
to resolve them through. Always through the module, never imported by name, so that a test
can put a fake in a dependency's place.
"""

from __future__ import annotations

from holahost_django import DjangoUnitOfWork
from holahost_http import Scope

from application.ports.owner_scope import OwnerScope
from application.ports.queue import IndexingQueue
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.vector import VectorSearch
from infrastructure.db.django.document_sources import DjangoDocumentSources
from infrastructure.db.django.documents_repo import DjangoDocumentsRepo
from infrastructure.db.django.owner_scope import DjangoOwnerScope
from infrastructure.vector.django_vector_search import DjangoVectorSearch
from interface.http.singletons import indexing_queue_for
from interface.singletons import get_embedding_model, get_settings

__all__ = [
    "get_document_sources",
    "get_documents_repo",
    "get_embedding_model",
    "get_indexing_queue",
    "get_owner_scope",
    "get_settings",
    "get_uow",
    "get_vector_search",
]


def get_uow() -> DjangoUnitOfWork:
    """One per request: a view builds it once and hands the same object to the use case
    and to the owner scope, which binds the owner on the transaction it opens."""
    return DjangoUnitOfWork()


# The four below are annotated with the port each returns, not the adapter: that is where
# mypy checks the adapter against its protocol.


def get_owner_scope(uow: DjangoUnitOfWork) -> OwnerScope:
    return DjangoOwnerScope(uow)


# The three ORM adapters take no unit of work, unlike their SQLAlchemy peers: the ORM runs on
# the calling thread's connection, in whatever transaction the use case has open on it.


def get_documents_repo() -> DocumentsRepo:
    return DjangoDocumentsRepo()


def get_document_sources() -> DocumentSources:
    return DjangoDocumentSources()


def get_vector_search() -> VectorSearch:
    return DjangoVectorSearch()


def get_indexing_queue(scope: Scope) -> IndexingQueue:
    """Per request, from its ASGI scope, so the request's id rides along with its task;
    neither stack's own — the same adapter as the FastAPI stack's."""
    return indexing_queue_for(scope)
