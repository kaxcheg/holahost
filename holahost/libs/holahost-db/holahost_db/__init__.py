"""holahost-db: what every Holahost service's persistence shares, whichever stack runs it.

The transaction boundary as a port, the three ways storage fails, the Postgres identities,
role provisioning — and nothing of either ORM. What binds these to one lives in that
stack's own library: ``holahost_sqlalchemy`` (SQLAlchemy and Alembic) and
``holahost_django`` (Django ORM and its migrations).
"""

from holahost_db.connection import (
    DEFAULT_LOCK_TIMEOUT_MS,
    DEFAULT_POOL_MAX_CONNECTIONS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    TRANSACTION_ISOLATION,
    session_options,
)
from holahost_db.driver_errors import classify_driver_error
from holahost_db.exceptions import (
    ConcurrentUpdateError,
    IntegrityError,
    StorageUnavailableError,
)
from holahost_db.ports import UnitOfWork
from holahost_db.provisioning import provision_app_role
from holahost_db.retry import DEFAULT_MAX_RETRIES, retry_on_concurrent_update
from holahost_db.rls import DEFAULT_OWNER_SETTING, RLS_BYPASSED_MESSAGE, ROLE_BYPASSES_RLS_QUERY
from holahost_db.settings import (
    AppRoleSettings,
    PostgresLocation,
    SuperuserSettings,
    postgres_dsn,
)

__all__ = [
    "DEFAULT_LOCK_TIMEOUT_MS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_OWNER_SETTING",
    "DEFAULT_POOL_MAX_CONNECTIONS",
    "DEFAULT_POOL_TIMEOUT_SECONDS",
    "DEFAULT_STATEMENT_TIMEOUT_MS",
    "RLS_BYPASSED_MESSAGE",
    "ROLE_BYPASSES_RLS_QUERY",
    "TRANSACTION_ISOLATION",
    "AppRoleSettings",
    "ConcurrentUpdateError",
    "IntegrityError",
    "PostgresLocation",
    "StorageUnavailableError",
    "SuperuserSettings",
    "UnitOfWork",
    "classify_driver_error",
    "postgres_dsn",
    "provision_app_role",
    "retry_on_concurrent_update",
    "session_options",
]
