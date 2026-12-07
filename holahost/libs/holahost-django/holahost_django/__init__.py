"""holahost-django: the platform's rules, bound to Django.

One of the two stacks a Holahost service is served by, and both of its halves in one
library because Django is both: a web binding — the peer of ``holahost_fastapi`` — and a
persistence binding — the peer of ``holahost_sqlalchemy``. What a service needs to serve
its contract from Django REST Framework over Django ORM on the rules ``holahost_http``,
``holahost_auth`` and ``holahost_db`` state for both stacks: the edge, the caller, the
exception mapping, the transaction boundary, the storage error contract and row-level
security. The bindings export the same names for the same roles.

Absent from this namespace: ``holahost_django.auth``, ``error_handlers``, ``negotiation``,
``fields`` and ``parsers`` — Django REST Framework reads Django's settings while its
modules are imported, so they can only be imported once ``setup_django`` has run, which a
composition root does after it imports this package, not before. A view imports
``current_token`` from ``holahost_django.auth``.
"""

from holahost_django.conf import setup_django, storage_settings
from holahost_django.database import (
    app_database,
    close_pool,
    ping_database,
    superuser_database,
)
from holahost_django.edge import create_edge_app, service_settings
from holahost_django.rls import assert_rls_is_enforced, bind_rls_owner
from holahost_django.translation import translate_db_errors
from holahost_django.uow import DjangoUnitOfWork

__all__ = [
    "DjangoUnitOfWork",
    "app_database",
    "assert_rls_is_enforced",
    "bind_rls_owner",
    "close_pool",
    "create_edge_app",
    "ping_database",
    "service_settings",
    "setup_django",
    "storage_settings",
    "superuser_database",
    "translate_db_errors",
]
