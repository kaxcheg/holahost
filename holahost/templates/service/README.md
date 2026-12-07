# Service template

The skeleton of a new Holahost Resource or Orchestration Service. Copy the tree, fill in the
placeholders, and delete what the service does not need.

```
mkdir -p holahost/services/<svc>
git archive HEAD:holahost/templates/service | tar -x -C holahost/services/<svc>
rm holahost/services/<svc>/README.md
cd holahost/services/<svc>
grep -rl '<svc>' . | xargs sed -i 's/<svc>/my-service/g'
grep -rl '<Svc>' . | xargs sed -i 's/<Svc>/MyService/g'
grep -rl 'svc_label' . | xargs sed -i 's/svc_label/my_service/g'
(cd backend && poetry install)
make openapi
```

`git archive`, not `cp -r`: a checkout where the template has been worked on also holds its
untracked `.venv` and tool caches, and a copied `.venv` is the template's environment — its
editable install still points at the template's `app/`. Only what git tracks is copied.

`make openapi` last, rather than leaving `docs/openapi.json` to the `sed`: the contract carries the
service's name in places a substitution does not reach — an operation id is derived from the path —
so it is regenerated, and `make openapi-check` passes from then on.

| Placeholder | Where | Replace with |
|---|---|---|
| `<svc>` | everywhere | the service name: the container, the ECR repository, the path segment and the secret prefix |
| `<Svc>` | `infra/envs/*/main.tf` | the same name in PascalCase, the metric namespace |
| `svc_label` | `backend/app/infrastructure/db/django/apps.py` | the same name in snake_case: the label Django records the service's migrations under, which has to be a Python identifier |
| `<One sentence on what this service is for.>` | `backend/pyproject.toml`, `backend/app/interface/fastapi/app.py` | by hand, then `make openapi` carries it into `docs/openapi.json` |
| `ARG WEB_STACK` | `Dockerfile` | `ARG WEB_STACK=fastapi` or `ARG WEB_STACK=django`: the stack this service's environments run. The template leaves it without a value, and a build that names no stack stops with that message |

`name` in `backend/pyproject.toml` is not a placeholder: the template keeps a real package name so
its own gates run (see the comment there), and a copy renames it by hand.

## Two web stacks, as equals

The platform serves a service from one of two stacks, and prefers neither:

| | `fastapi` | `django` |
|---|---|---|
| Web framework | FastAPI | Django REST Framework |
| Persistence | SQLAlchemy Core | Django ORM |
| Migrations | Alembic | Django's migrations |
| Platform binding | `holahost-fastapi`, `holahost-sqlalchemy` | `holahost-django` |

The template ships both, wired end to end, behind the same ports and the same published
contract. Nothing in it is one stack's with the other bolted on — each has the same parts under
the same names, and the two of a pair lie side by side:

| What | `fastapi` | `django` |
|---|---|---|
| The interface binding | `app/interface/fastapi/` | `app/interface/django/` |
| The application factory | `interface/fastapi/app.py` | `interface/django/app.py` |
| The per-request composition | `interface/fastapi/dependencies.py` | `interface/django/dependencies.py` |
| The health route | `interface/fastapi/health.py` | `interface/django/health.py` |
| The storage | `infrastructure/db/sqlalchemy/` | `infrastructure/db/django/` |
| The tables | `schema.py` in it | `models.py` in it |
| The repositories | `<x>_repo.py` in it | `<x>_repo.py` in it |
| The migrations | `migrations/` in it | `migrations/` in it |
| The process entry point | `scripts/bootstrap_fastapi.py` | `scripts/bootstrap_django.py` |
| The migration tool's command line | `python -m scripts.alembic_manage` | `python -m scripts.django_manage` |
| The Poetry group | `fastapi` | `django` |
| Test support | `tests/_support/fastapi.py` | `tests/_support/django.py` |
| Tests | `tests/**/db/sqlalchemy/`, `tests/unit/interface/fastapi/` | `tests/**/db/django/`, `tests/unit/interface/django/` |

What belongs to neither is written once and read by both: the domain and the application
layer, `config/`, and `app/interface/http/` — the base path, the edge's values, the error
contract, the process-wide singletons. A repository goes into its stack's folder under the
same file name as its peer (`db/sqlalchemy/<x>_repo.py`, `db/django/<x>_repo.py`), and both
implement one port.

Two folders of one shape is the platform's rule, not a habit of this tree (the frame
specification, "Two web stacks behind one contract"), and what a service adds for one stack
goes at the same path in the other. It is why Alembic's files are not at the project root,
where it would put them, but in `db/sqlalchemy/migrations/` — the peer of
`db/django/migrations/`, which is where Django looks unasked. Alembic is told where its
half is by the script its command line goes through —
`python -m scripts.alembic_manage revision --autogenerate`, not a bare `alembic`.

Three places name no stack at all, and that is what makes the choice a one-line decision:
`scripts/asgi.py` (what uvicorn serves) and `scripts/migrate.py` (what the deploy migrates
with) read the image's `WEB_STACK`, and the image gets it from the Dockerfile's
`ARG WEB_STACK`, which also selects the Poetry group that is installed. An image therefore
carries one stack and nothing of the other — `make ci-image` builds both and checks exactly
that. The decision is made once: a database is migrated by one stack's tool for its whole
life, and moving an environment that already has one to the other stack is a manual
procedure (the frame specification has it).

**A service that keeps one stack** deletes the other's column of the table above, its
import-linter contract and the forbidden-module lists that name it in `backend/pyproject.toml`,
its tests, and its name from `WEB_STACKS` in the `Makefile` — and the dispatch in
`scripts/asgi.py` and `scripts/migrate.py` becomes a single line each. Keeping both costs one
thing: every schema change is written twice.

`docs/openapi.json`, the published contract, is one document for both stacks. It is written
by `make openapi` from the FastAPI stack's route declarations (`scripts/dump_openapi.py`),
and the integration suite holds the Django stack to the same answers.

## What is here, and what is deliberately not

This template is small, and that is the result of the libraries rather than an omission.
Most of what a service used to have to get right — the middleware stack and its order, the
exception-to-envelope mapping, the storage error contract, the JSON logger and its
allowlist, the two Postgres identities — is in `holahost/libs/` and is *called* from here,
not copied into here.

What remains is genuinely per-service:

| File | What you decide in it |
|---|---|
| `Makefile` | the service name, its image size budget and the web stacks it ships; everything else is `include`d |
| `Dockerfile` | the stack its environments run — the `ARG WEB_STACK` line |
| `backend/pyproject.toml` | the service's own dependencies: what both stacks share in `main`, a stack's own in its group. The tool configuration is already correct and is the part worth copying verbatim — see below |
| `backend/app/domain/exceptions.py` | which request fields a violation can name. The type itself, its place in `SILENT_500_TYPES` and the tests of both stay as they are |
| `backend/app/interface/http/api_base.py` | the one line that is the service's identity |
| `backend/app/interface/http/edge.py` | which routes are public, which rate-limit bucket a request falls into, what an absent `X-Request-ID` is answered with |
| `backend/app/interface/http/errors.py` | `ERROR_CONTRACT`: which errors the service publishes and with what status — under either stack |
| `backend/app/interface/fastapi/error_schemas.py` | the published shape of those errors, as `docs/openapi.json` states it |
| `backend/app/config/logging.py` | the fields the service logs beyond the platform's core set |
| `backend/app/config/settings.py` | the service's own settings, on top of the Postgres and JWT ones |
| `backend/app/scripts/startup.py` | what a process does before it builds its application, whichever stack serves: the secrets it fetches |
| `backend/app/scripts/bootstrap_fastapi.py`, `bootstrap_django.py` | the startup guards this service needs — the same ones in both |
| `backend/tests/integration/conftest.py` | the app role's name and password, and the tables test isolation truncates |

Deliberately absent: any domain beyond its exception type. No entities, no value objects, no
use cases, no repositories, no tables — a template that guessed at those would be answering a
question it cannot have been asked yet. For the same reason neither stack has a route beyond
health: the first one adds its router and schemas to `interface/fastapi/`, its view and
serializers to `interface/django/`, and what the operation does to `interface/http/`, where
both call it. The exception type is not a guess: the platform fixes its name, its base and its
`field`, and it works only once `interface/http/errors.py` lists it in `SILENT_500_TYPES`. A
service that declares it and forgets that line answers a defect with a traceback outside the
JSON log, and nothing fails. Absent for the same reason as the domain:
`tests/_support/fakes.py` and `builders.py` — port doubles and entity builders only exist
once there are ports and entities.

`docs/openapi.json` is generated (`make openapi`, the last step of the copy) and checked in, so
`make openapi-check` — a CI gate — passes from the first commit rather than on the day someone
remembers it.

## The test skeleton

`make test` and `make test-int` both pass on the copied tree, on both stacks, and what they
exercise is the wiring most likely to be got wrong:

- `tests/integration/conftest.py` brings up Postgres through testcontainers, runs the
  deploy's migration step (`python -m scripts.migrate`, as a process, with `WEB_STACK` in its
  environment), and then creates the application's role **by calling the deploy's own
  `provision_app_role`**. The role matters: testcontainers connects as a superuser, and
  a superuser bypasses row-level security unconditionally — no policy, no `FORCE ROW LEVEL
  SECURITY`, changes that. A suite that runs as the superuser never exercises owner
  isolation, it only assumes it.
- The same file serves a real JWKS endpoint from a stdlib HTTP server, mints RS256 tokens
  against it, and builds **both** applications as their entry points do — `fastapi_app` and
  `django_app`, on one database — so `client` (`tests/integration/interface/http/conftest.py`)
  is the real application once per stack: real middleware, real validation, real database,
  and every end-to-end test runs against both without saying which.
- `holahost_http.testing.AsgiClient` drives both. It is neither framework's test client —
  what it drives is an ASGI application, which both stacks are.
- Every environment patch is a `pytest.MonkeyPatch.context()` rather than a session-scoped
  fixture, which is undone only at the end of the run — late enough for the container's
  random port to leak into unit tests collected afterwards.
- `tests/integration/infrastructure/db/test_migration_stacks.py` runs each stack's migration
  step alone, on a database of its own, and compares the catalogs they leave: the two tools
  build one schema. With the first table it is the one test that fails when a schema change
  was written for one tool only.
- `sqlalchemy/test_schema.py` and `django/test_schema.py`, beside it, ask each tool whether
  its migrations build what its stack declares (`alembic check`, `makemigrations --check`).
  Both hold on the empty template and start to bite with the first table: a table or a model
  declared without its migration fails its own stack's test.
- `tests/integration/scripts/test_asgi_entry_point.py` starts the container's own command —
  `uvicorn scripts.asgi:app` — once per stack, and talks to it through a socket.
- `tests/unit/interface/http/test_errors.py` holds both declarations of `errors.py` to their
  statuses with no framework in sight; `tests/unit/interface/fastapi/test_errors.py` and
  `tests/unit/interface/django/test_errors.py` show that each stack's binding answers by that
  table, and that an untranslated `DomainValidationError` answers `500` with an empty body
  and its reason in the log.
- `tests/_support/fastapi.py` registers the service's exception handlers on a bare FastAPI
  app, and `tests/_support/django.py` sets Django up with the service's own settings and no
  database. Without them a test that builds a minimal app gets `500` for every published
  error and quietly measures the wrong thing.

A unit test of the Django stack imports nothing of Django at the top of its module: Django's
settings are set once per process, by `build_views_app`, and Django REST Framework reads them
as it is imported. In one process the integration suite has to come first — it sets Django up
against the real database — which is the order a bare `pytest` collects in.

## The tool configuration is the valuable part of `pyproject.toml`

Not the rule list, but the workarounds under it:

- `packages = [...]` rather than `package-mode = false`: the latter works for pytest and
  mypy (both have their own path settings) but leaves `import-linter` unable to resolve the
  packages at all, because it has only real Python import resolution.
- `--import-mode=importlib`: pytest's default mode puts each test file's first
  `__init__.py`-less ancestor on `sys.path`, so `tests/unit/application/` shadows the real
  `application` package.
- `namespace_packages` + `explicit_package_bases`: mypy's own instance of the same bug —
  two `test_exceptions.py` in different directories collide as one module name.
- `plugins = ["pydantic.mypy"]`: without it every `BaseSettings` field looks like a
  required constructor argument. There is no Django plugin on purpose: it imports a settings
  module, and this service has none — a model's fields carry their types written out instead
  (`infrastructure/db/django/models.py`).
- `per-file-ignores` for `S101` and the hardcoded-secret rules in tests: `assert` is
  pytest's whole idiom, and a fake secret literal in a test reads as a leak to the checker.
- The three import-linter contracts under "Layered architecture": what both stacks share
  imports neither, and neither stack imports the other. They are what keeps an image that
  carries one stack from failing on an import of the other, and they grow with the service —
  a new adapter is listed by its stack.

## Where to start

1. `Makefile`, `Dockerfile`'s `ARG WEB_STACK`, `backend/pyproject.toml`, `api_base.py`,
   `db/django/apps.py`'s label — the identity, and the stack.
2. `docker-compose.yml` + `infra/envs/dev/.env.example` — the local stack. Drop the
   `postgres` service if the service stores nothing.
3. `application/exceptions/__init__.py` and `interface/http/errors.py` — the error
   vocabulary, before any route exists. It is the contract, and it is cheapest now.
4. Domain, use cases, adapters, routes — each adapter and each route once per stack the
   service ships.
5. `infra/` and the CI stub — copy the shape from an existing service; both are short and
   mostly a call into a platform module. The stub installs and gates only this service's
   package (the repo-root Python hooks are skipped in CI), and its path filter matches
   `holahost/libs/`, so a library change re-checks the service.
