"""holahost-sqlalchemy: the platform's persistence rules, bound to SQLAlchemy and Alembic.

One of the two persistence bindings, the peer of ``holahost_django``'s: what a service
needs to keep its data through SQLAlchemy Core on the rules ``holahost_db`` states for both
— the transaction boundary, the storage error contract, row-level security, the pool's
limits — and the environment its Alembic revisions run in.

``holahost_sqlalchemy.alembic_env`` is deliberately absent from this namespace: it is
deploy-time machinery, and a serving process has no business importing Alembic.
"""

from holahost_sqlalchemy.database import (
    DEFAULT_POOL_SIZE,
    build_engine,
    ping_database,
    sqlalchemy_url,
)
from holahost_sqlalchemy.rls import assert_rls_is_enforced, bind_rls_owner
from holahost_sqlalchemy.translation import translate_db_errors
from holahost_sqlalchemy.uow import SqlAlchemyUnitOfWork

__all__ = [
    "DEFAULT_POOL_SIZE",
    "SqlAlchemyUnitOfWork",
    "assert_rls_is_enforced",
    "bind_rls_owner",
    "build_engine",
    "ping_database",
    "sqlalchemy_url",
    "translate_db_errors",
]
