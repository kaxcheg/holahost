# holahost-db

The persistence rules every Holahost service obeys, stated once and for no ORM: the storage
error contract, the transaction boundary, the two identities a service connects with, and
the deploy-time provisioning that keeps them apart.

A service keeps its data through one of two persistence stacks — SQLAlchemy Core with
Alembic, or Django ORM with Django's migrations — and the platform treats them as equals.
This library is what both obey; it imports neither, only the Postgres driver, and an import
contract (`pyproject.toml`) holds it to that. Each stack has a binding that turns these
rules into its ORM's own objects, and the two export the same names for the same roles:
[`holahost-sqlalchemy`](../holahost-sqlalchemy/README.md) and the persistence half of
[`holahost-django`](../holahost-django/README.md).

Consumed as a [path dependency](../../README.md#shared-libraries).

## Why a library and not a copy per service

Not for the line count. Every piece here is something that goes wrong in a way nothing
reports until it matters:

- **The classification.** `QueryCanceled` is a *concurrency* failure, because a lock-wait
  timeout is one and its transaction is already rolled back. `InsufficientPrivilege` is an
  *integrity* failure, because that is how a row-level-security `WITH CHECK` rejection
  surfaces. An error with no driver error behind it is *unavailable*, because a pool
  checkout timeout and a connection-invalidation signal arrive that way. Get any of the
  three wrong and a retryable failure becomes a 500, or a defect gets retried — and with
  the classification in one place, one failure is the same type under either stack.
- **The password.** A DSN built by interpolation breaks on a generated password containing
  `@`; a role password composed by an ORM's literal processor doubles a `%` and locks the
  service out of its own database on the next connect. Both are silent until a rotation
  produces the wrong character.
- **The two identities.** Isolation by row-level security is worth exactly nothing if the
  application connects as a role that bypasses it, and nothing in a passing test suite
  says so.
- **The limits.** How many connections one process may hold and how long a statement may
  run are facts about the database, not about the pool that holds the connections.
  Switching a service's stack must change neither.

## What it provides

| Piece | What it does |
|---|---|
| `StorageUnavailableError`, `ConcurrentUpdateError`, `IntegrityError` | The three ways storage fails, split by what the caller does about each. |
| `classify_driver_error` | A psycopg error, however an ORM wrapped it -> one of the three. The classification behind both bindings' `translate_db_errors`. |
| `UnitOfWork` | The transaction boundary an application layer declares; each binding implements it. |
| `retry_on_concurrent_update` | Re-runs a whole transaction the database rolled back. |
| `PostgresLocation`, `AppRoleSettings`, `SuperuserSettings`, `postgres_dsn` | The two identities, and correct DSN assembly — a plain `postgresql://` DSN, with no ORM's driver suffix. |
| `DEFAULT_POOL_MAX_CONNECTIONS`, `DEFAULT_POOL_TIMEOUT_SECONDS`, `DEFAULT_STATEMENT_TIMEOUT_MS`, `DEFAULT_LOCK_TIMEOUT_MS`, `session_options` | What a serving process's pool and sessions are configured *to*, whichever stack's pool it is. |
| `DEFAULT_OWNER_SETTING`, `ROLE_BYPASSES_RLS_QUERY`, `RLS_BYPASSED_MESSAGE` | Row-level security's constants: the setting a policy reads, and the startup check's query and refusal — the bindings run them on their own connections. |
| `provision_app_role` | Create/re-assert the unprivileged role, its password and its grants — on the driver alone, so the deploy step is the same in both stacks' images. |

What needs an ORM's objects is in the bindings, under one name in both: the pool
(`build_engine` / `app_database`), the unit of work (`SqlAlchemyUnitOfWork` /
`DjangoUnitOfWork`), `translate_db_errors`, `bind_rls_owner`, `assert_rls_is_enforced` and
`ping_database`.

## What it does not provide

**Repositories, schema, or a base class for either.** Scoping a transaction to its owner is
one `bind_rls_owner` call on the unit of work's connection, once per transaction, and
nothing a repository then repeats; a base class over repositories would have to fix the
*set of methods* a repository has, which is the one thing that is genuinely per-service.

**The row-level-security policy.** A migration's SQL is history — it records what was
applied — so a helper that changed later would change the meaning of migrations already
run. Write it out in the migration, next to the table it protects — in both tools'
migrations, as the same SQL:

```sql
ALTER TABLE things ENABLE ROW LEVEL SECURITY;
ALTER TABLE things FORCE ROW LEVEL SECURITY;   -- ENABLE alone does not apply to the owner
CREATE POLICY owner_isolation ON things
    USING      (owner_subject = current_setting('app.current_owner', true))
    WITH CHECK (owner_subject = current_setting('app.current_owner', true));
```

A child table derives visibility through its parent rather than carrying its own owner
column, so the parent's policy is the only place the rule is stated:

```sql
CREATE POLICY owner_isolation ON parts
    USING      (thing_id IN (SELECT id FROM things))
    WITH CHECK (thing_id IN (SELECT id FROM things));
```

`FORCE` matters: without it the policies do not apply to the role that owns the table. And
no `FORCE` closes the superuser hole — a superuser bypasses row-level security
unconditionally, which is what each binding's `assert_rls_is_enforced` is for.

**Row-level security at all, for a service that has no subject to isolate.** A ledger read
by an operator and aggregated by client needs neither `bind_rls_owner` nor the setting.

**Migrations.** Each stack migrates the schema with its own tool — Alembic, or Django's
migrations — and a database is migrated by one of them for its whole life, so nothing here
reads one tool's record for the other. The rule is the framework specification's
("Two web stacks behind one contract").

## The two identities

| | Creates the schema | Serves traffic |
|---|---|---|
| Model | `SuperuserSettings` | `AppRoleSettings` |
| Who | the database container's initdb superuser | the role `provision_app_role` creates |
| Used by | the migration run (`python -m scripts.migrate`, either stack's tool), `provision_app_role` | the application process |
| Privileges | owns the tables, may create extensions and policies | `LOGIN NOSUPERUSER NOBYPASSRLS`, DML on `public`, no ownership |

Deploy order is fixed and each step depends on the one before: the migration run
(`python -m scripts.migrate`) creates the tables as their owner, then `provision_app_role`
grants the app role DML on whatever now exists, then the container swaps. Provisioning runs
*every* deploy, not once: it is also what applies a rotated password, since the Postgres
image sets one at initdb and never again.

```python
provision_app_role(
    superuser_dsn=SuperuserSettings().database_url.get_secret_value(),
    app_user=app.postgres_user,
    app_password=app.postgres_password.get_secret_value(),
)
```
