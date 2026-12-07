# holahost-sqlalchemy

The platform's persistence rules, bound to SQLAlchemy and Alembic.

A Holahost service keeps its data through one of two persistence stacks — SQLAlchemy Core
with Alembic, or Django ORM with Django's migrations — behind the same ports. The rules both
obey are stated once, in [`holahost-db`](../holahost-db/README.md), which knows neither. This
library is one of the two bindings; its peer is the persistence half of
[`holahost-django`](../holahost-django/README.md), and the two export the same names for the
same roles.

## What it provides

| Name | Role | Peer in `holahost-django` |
|---|---|---|
| `build_engine` | the serving process's connection pool, configured to the platform's limits and timeouts | `app_database` |
| `SqlAlchemyUnitOfWork` | the `UnitOfWork` port: one transaction per `with` block | `DjangoUnitOfWork` |
| `translate_db_errors` | SQLAlchemy's errors → the three storage failures | `translate_db_errors` |
| `bind_rls_owner` | scope the transaction to a subject, for the policies to read | `bind_rls_owner` |
| `assert_rls_is_enforced` | refuse to start as a role that bypasses row-level security | `assert_rls_is_enforced` |
| `ping_database` | one trivial query, for a health route | `ping_database` |
| `alembic_env.run_migrations` | the whole of a service's Alembic `env.py`, minus its `MetaData`: every Alembic command connects as the superuser | — (Django needs no such file; who connects is a setting: `storage_settings(database=superuser_database(…))`) |
| `sqlalchemy_url` | the platform's `postgresql://` DSN with this stack's driver named | — |

## What it does not provide

- **The rules themselves.** Which driver error is retryable, what the pool's ceiling is, how
  long a statement may run, what a role that bypasses RLS is told — all of that is
  `holahost-db`'s, and is the same under either stack by construction rather than by two
  copies kept in step.
- **A schema.** A service declares its tables (`infrastructure/db/sqlalchemy/schema.py`) and
  writes its own revisions.
- **Anything of a web framework.** A service's FastAPI binding is
  [`holahost-fastapi`](../holahost-fastapi/README.md); this library imports neither.

## Wiring a service

```python
# The composition root: one engine per process, one unit of work per request.
engine = build_engine(settings.database_url.get_secret_value())
assert_rls_is_enforced(engine)          # only where rows belong to a subject

uow = SqlAlchemyUnitOfWork(engine)
with uow:
    bind_rls_owner(uow.connection(), owner=subject)
    with translate_db_errors():
        uow.connection().execute(...)
```

```python
# infrastructure/db/sqlalchemy/migrations/env.py — the whole file.
from holahost_sqlalchemy.alembic_env import run_migrations
from infrastructure.db.sqlalchemy.schema import metadata

run_migrations(metadata)
```

The deploy's migration step is Alembic's own `upgrade head` and needs nothing of this
library beyond that `env.py`: a service runs it through its `scripts/alembic_manage.py`,
which passes Alembic the location of `alembic.ini` — in `infrastructure/db/sqlalchemy/migrations/`,
beside `env.py` and the revisions, the peer of the Django stack's
`infrastructure/db/django/migrations/` — so a command runs from any directory.

`alembic_env` is not re-exported from the package root: it is deploy-time machinery, and a
serving process has no business importing Alembic. An import-linter contract keeps the
modules a serving process does import free of it.
