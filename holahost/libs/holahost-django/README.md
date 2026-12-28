# holahost-django

The platform's rules, bound to Django.

A Holahost service is served by one of two stacks — Django REST Framework over Django ORM, or
FastAPI over SQLAlchemy — and the platform treats them as equals. The rules both obey are
stated once, in [`holahost-http`](../holahost-http/README.md),
[`holahost-auth`](../holahost-auth/README.md) and [`holahost-db`](../holahost-db/README.md),
which know neither. This library is the Django stack's binding of them — both halves in one
package, because Django is both a web framework and an ORM. Its peers are
[`holahost-fastapi`](../holahost-fastapi/README.md) for the web half and
[`holahost-sqlalchemy`](../holahost-sqlalchemy/README.md) for the persistence half, and the
bindings export the same names for the same roles.

An image is built for one stack (`WEB_STACK`, see `holahost_http.web_stack`) and carries
nothing of the other; an import contract (`pyproject.toml`) keeps FastAPI, Starlette,
SQLAlchemy and Alembic out of this package.

Consumed as a [path dependency](../../README.md#shared-libraries), from a service's `django`
dependency group.

## Why a library and not a copy per service

Every piece here is a place where Django's default is reasonable for a Django project and
wrong for this platform, silently:

- **The edge.** Django's ASGI handler reads the whole request body before a view — or a
  Django middleware — runs. Authentication, the rate limit and the size cap written the
  Django way would therefore accept every byte of an oversized, unauthenticated upload and
  only then refuse it. The platform's four ASGI middleware wrap Django's application from
  the outside instead, in the platform's order, from the builder both stacks use
  (`holahost_http.edge_stack`).
- **The envelope.** DRF answers a validation failure with a map of field errors, a missing
  route with HTML, and an unhandled exception with a debug page or a bare 500. A caller
  must not be able to tell which stack answered, so every one of those is mapped onto the
  platform's `{"error": {code, message, details}}` by `holahost_http.ErrorAnswers` — the
  one mapping both stacks' bindings ask.
- **The transaction.** Django's connection is per thread and autocommits: left to itself
  the ORM commits statement by statement, on a connection it keeps until the request ends.
  `DjangoUnitOfWork` is the port's one transaction boundary — the block in which a use
  case's statements are atomic, its row locks are held, and one pooled connection is taken
  and given back. Opening it is the use case's; an ORM repository runs on the thread's
  connection and neither holds the unit of work nor checks for one.

## What it provides

The web half — peer of `holahost-fastapi`:

| Piece | What it does | Peer |
|---|---|---|
| `create_edge_app` | Django's ASGI application behind the platform's edge, with the lifespan protocol a real server speaks. | `create_edge_app` |
| `service_settings` | The settings of a serving process: `storage_settings` plus DRF wired to the edge and the service's error contract. What FastAPI's `create_edge_app` takes as arguments and Django learns from its settings. | (arguments of `create_edge_app`) |
| `holahost_django.auth` | `current_token` — a view's typed handle on the caller the edge validated — `edge_scope`, and the DRF authentication and permission classes built on it. | `current_token` |
| `holahost_django.error_handlers` | DRF's and Django's exception types -> `holahost_http.ErrorAnswers`: the DRF exception handler and the four error views. | `register_error_handlers` |
| `holahost_django.negotiation` | JSON-only content negotiation. | — |
| `holahost_django.fields` | `StrictCharField`, `StrictIntegerField`, `StrictFloatField`, `StrictSerializer` — request parsing that refuses what the FastAPI stack's strict Pydantic models refuse. | — |
| `holahost_django.parsers` | `EmptyFormParser`, for a multipart route called with no body at all. | — |
| `holahost_django.urls` | The root URL configuration: the service's routes under its base path, to the letter, and the four error views. | (router mounting in `create_edge_app`) |

The persistence half — peer of `holahost-sqlalchemy`:

| Piece | What it does | Peer |
|---|---|---|
| `storage_settings`, `setup_django` | Django's settings for a process that only needs the ORM — a migration run, a management command — and the one call that applies settings. Configured in code: there is no settings module and no `DJANGO_SETTINGS_MODULE`. | — |
| `app_database`, `superuser_database` | A `DATABASES` entry for each of the two identities (`holahost_db.AppRoleSettings`, `SuperuserSettings`): the application's with a connection pool and timeouts at the platform's numbers, and its values bound by the server as the SQLAlchemy stack's are — never spliced into a statement's text, which Postgres logs whole when the statement fails; the superuser's with none of these, as DDL takes no bound values. | `build_engine` |
| `DjangoUnitOfWork` | `holahost_db.UnitOfWork` on Django's connection: one transaction per `with` block, committed or rolled back, the connection returned to the pool on exit. | `SqlAlchemyUnitOfWork` |
| `translate_db_errors` | Django's database errors -> the three storage types, through `holahost_db.classify_driver_error`. | `translate_db_errors` |
| `bind_rls_owner`, `assert_rls_is_enforced` | Row-level security on Django's connection: scope a transaction, and refuse to serve as a role that bypasses it. | the same names |
| `ping_database`, `close_pool` | A readiness probe's one query, and the pool's shutdown. | `ping_database` |

`auth`, `error_handlers`, `negotiation`, `fields`, `parsers` and `urls` are not re-exported
from the package root: each imports Django REST Framework, which reads Django's settings as
it loads. Import them after `setup_django` — in practice, from the modules Django itself
imports through the URL configuration. `migrations` is not re-exported either: it is
deploy-time machinery, like its SQLAlchemy peer.

## What it does not provide

**The rules themselves.** The middleware and their order, what an exception is answered
with, the storage classification, the pool's ceiling and the timeouts are `holahost-http`'s,
`holahost-auth`'s and `holahost-db`'s — the same code under either stack.

**Models, repositories, views or serializers.** Those are the service's, as the SQLAlchemy
schema and the FastAPI routes are. What a view *does* is not this package's either: a
service keeps it in one framework-neutral module (`interface/http/`) that both its FastAPI
routes and its DRF views call, so the two stacks differ only in how a request is parsed and
an answer shaped.

**A settings module.** `settings.configure()` is called once per process with a dict built
from the service's validated `Settings`. A second source of configuration — and a second
place a database password could come from — is what that avoids. The cost is that
`django-stubs`' mypy plugin, which imports a settings module, cannot be used; a service's
models annotate their fields explicitly instead.

**Django middleware, sessions, the admin, `auth`, `contenttypes`.** `MIDDLEWARE` is empty
and `INSTALLED_APPS` holds the service's own app and `rest_framework`. The caller is a
`holahost_auth.TokenContext` in the ASGI scope, never a Django user.

**The published schema.** A service publishes one `docs/openapi.json` for both stacks.
This package generates none; what holds a service's Django stack to the document is the
service's parity tests — both applications on one database, every request sent to both, the
answers compared.

## Wiring a service

The serving process, in the service's `scripts/bootstrap_django.py` and
`interface/django/app.py`:

```python
setup_django(
    service_settings(
        installed_apps=["infrastructure.db.django"],   # models, repositories, migrations
        database=app_database(settings),          # the unprivileged role, pooled
        api_base_url="/api/rag-documents",
        urlconf="interface.django.urls",          # the service's routes, base path omitted
        error_contract=ERROR_CONTRACT,            # the same table the FastAPI stack passes
        silent_500_types=(DomainValidationError,),
    )
)
assert_rls_is_enforced()
app = create_edge_app(
    authentication=Middleware(HolahostAuthMiddleware, config=AuthConfig(), public_paths=(HEALTH_PATH,)),
    rate_limiter=get_rate_limiter(),
    bucket_for=bucket_for,
    max_request_body_size=body_cap_for_upload(MAX_UPLOAD_SIZE),
    reported_body_limit=MAX_UPLOAD_SIZE,
    missing_request_id_error=MalformedRequestError(),
)
```

Together the two calls take what `holahost_fastapi.create_edge_app` takes in one: the edge's
arguments are the same, and what FastAPI is handed as arguments — the base path, the routes,
the error contract — Django reads from its settings. The order of the stack and the reasons
for it are in [holahost-http's README](../holahost-http/README.md#middleware-order).

A view reads its caller and writes its completion event through the ASGI scope, like a
FastAPI route:

```python
from holahost_django.auth import current_token, edge_scope

class ThingView(APIView):
    def post(self, request: Request) -> Response:
        caller = current_token(request)
        add_log_fields(edge_scope(request), kind="thing")   # holahost_http
        ...
```

A transaction scoped to an owner, and a repository inside it:

```python
with uow:
    # Once per transaction, before its first statement; the commit or rollback drops it.
    bind_rls_owner(uow.connection(), owner, setting="app.current_owner")
    things.get(thing_id)

class DjangoThingsRepo:
    def get(self, thing_id: UUID) -> Thing | None:
        with translate_db_errors():
            row = ThingRow.objects.filter(pk=thing_id).first()
        ...
```

The repository takes no unit of work and asks for no connection: the ORM runs on the
calling thread's connection, in the transaction the use case opened. `uow.connection()` is
for a statement the ORM has no word for — the `set_config` above — and raises outside
`with uow:`. That a use case calls its repositories inside a transaction is the use case's
own contract, and its own tests hold it to that: a fake repository that fails outside an
open unit of work. No adapter checks it.

## One schema, two migration tools

A schema change is written twice — an Alembic revision and a Django migration, each in its
stack's folder of the service's `infrastructure/db/`: `sqlalchemy/migrations/` and
`django/migrations/`. The Django folder is the service's Django app, so its migrations are where
Django looks by default and no setting says where they are.

The deploy's migration step is Django's own `migrate` and needs nothing more of this library:
a service runs it through its `scripts/django_manage.py`, which sets Django up with the ORM
alone, on the superuser's connection. A database is migrated by one of the two tools for its
whole life, so neither reads the other's record.

The two tools must build the *same* schema, name for name: the two stacks keep the same
promises only over the same constraints, indexes and policies. Where Django's defaults differ from the SQLAlchemy
naming convention the migration says so explicitly: constraint and index names are spelled
out on the model, a foreign key the ORM would name itself is created by `RunSQL`, and the
primary key — which Django always calls `<table>_pkey` — is renamed. `SILENCED_SYSTEM_CHECKS`
turns off the two checks this trips (`models.W045`, `models.E034`); the comments in
`conf.py` say why each is safe on Postgres. A service's integration suite builds a database
with each tool and compares the catalogs.

## Testing a service's Django side

Django's settings can be applied once per process. A service's integration suite therefore
sets Django up through the real entry point, against its test database, and the unit tests
of its DRF views set it up — only if nothing has yet — over a database that does not exist.
In one `pytest` run the integration suite has to come first, which is the order a bare
`pytest` collects them in; run in the other order, the integration fixture fails with a
message saying so rather than serving requests against no database.
