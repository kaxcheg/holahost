"""The Django stack's worker entry point: secrets -> Settings -> logging -> Django -> the
Celery application. Exposes `app` at module level; `scripts/worker.py` — what the worker's
command names — imports it when the image was built for this stack.

The same sequence as `worker_fastapi.py`, with one step more: Django is set up from the
validated `Settings` — configuration, so in the parent; it opens no connection. Each pool
child then makes its own first connection, checks its role cannot bypass row-level
security, and loads the model (`_prepare_child`).

Django is set up with the ORM alone, as `django_manage.py` sets it up for a migration, on
the application's own — unprivileged — database identity: the worker serves no request, so
nothing of the application's HTTP set-up (`interface/django/app.py`: the routes, the error
contract, DRF) is loaded. Its peer `worker_fastapi.py` builds its engine the same way,
without going through `interface/fastapi/`.

The ORM adapters are imported inside the functions: their models cannot be imported before
Django is set up.
"""

from __future__ import annotations

from celery import Celery
from holahost_django import (
    DjangoUnitOfWork,
    app_database,
    assert_rls_is_enforced,
    setup_django,
    storage_settings,
)

from config.logging import configure_logging
from infrastructure.db.django.apps import DJANGO_APP
from interface.singletons import get_settings
from interface.worker.app import build_worker_app
from interface.worker.index_document import RunStorage
from scripts.startup import fetch_password_if_needed, load_embedding_model


def _prepare_child() -> None:
    # Owner isolation has one enforcement point — the RLS policies — and the worker scopes
    # every transaction to the owner its task names, like a request does.
    assert_rls_is_enforced()
    load_embedding_model()


def _storage() -> RunStorage:
    from infrastructure.db.django.document_sources import DjangoDocumentSources
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    uow = DjangoUnitOfWork()
    return RunStorage(
        uow=uow,
        owner_scope=DjangoOwnerScope(uow),
        documents_repo=DjangoDocumentsRepo(),
        document_sources=DjangoDocumentSources(),
    )


def bootstrap() -> Celery:
    fetch_password_if_needed()
    configure_logging()
    settings = get_settings()
    setup_django(storage_settings(installed_apps=[DJANGO_APP], database=app_database(settings)))
    return build_worker_app(settings.broker_url, prepare_child=_prepare_child, storage=_storage)


app = bootstrap()
