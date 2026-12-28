"""The FastAPI stack's worker entry point: secrets -> Settings -> logging -> the Celery
application. Exposes `app` at module level; `scripts/worker.py` — what the worker's
command names — imports it when the image was built for this stack.

The stack's storage is SQLAlchemy's, and the worker uses nothing of FastAPI: the engine is
built here, not through `interface/fastapi/dependencies.py`, which would import the web
framework for nothing.

The parent process builds the configuration only; the engine, the row-level-security guard
and the model are built in each pool child (`_prepare_child`) — an engine's pool must not
cross a fork.
"""

from __future__ import annotations

from functools import lru_cache

from celery import Celery
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, assert_rls_is_enforced
from sqlalchemy import Engine

from config.logging import configure_logging
from infrastructure.db.sqlalchemy.document_sources import SqlAlchemyDocumentSources
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.engine import build_engine
from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope
from interface.singletons import get_settings
from interface.worker.app import build_worker_app
from interface.worker.index_document import RunStorage
from scripts.startup import fetch_password_if_needed, load_embedding_model


@lru_cache
def _engine() -> Engine:
    return build_engine(get_settings().database_url.get_secret_value())


def _prepare_child() -> None:
    # Owner isolation has one enforcement point — the RLS policies — and the worker scopes
    # every transaction to the owner its task names, like a request does; a role that
    # bypasses the policies would write across owners while every test still passes.
    assert_rls_is_enforced(_engine())
    load_embedding_model()


def _storage() -> RunStorage:
    uow = SqlAlchemyUnitOfWork(_engine())
    return RunStorage(
        uow=uow,
        owner_scope=SqlAlchemyOwnerScope(uow),
        documents_repo=SqlAlchemyDocumentsRepo(uow),
        document_sources=SqlAlchemyDocumentSources(uow),
    )


def bootstrap() -> Celery:
    fetch_password_if_needed()
    configure_logging()
    # Fails fast on missing or invalid configuration, in the parent, before any child.
    settings = get_settings()
    return build_worker_app(settings.broker_url, prepare_child=_prepare_child, storage=_storage)


app = bootstrap()
