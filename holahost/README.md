# Holahost platform

Backend of Holahost: HTTP microservices on one Docker network, deployed to a single EC2 instance
behind an API Gateway. Services talk synchronously over HTTP — no broker, no event integration. Each
is an independent deploy unit owning its ECR repository, Terraform roots and pipelines, so rolling
one out touches nothing else.

This README is the short version; the framework specification — the full contract, the defaults a
service inherits and the reasoning behind them — is
[`docs/holahost_frame.md`](docs/holahost_frame.md).

## Service types

| Type | Role |
|---|---|
| **Authorization Service** (`auth`) | The platform's JWT issuer and only authentication point. Holds user identities and global `roles`; issues user tokens (authorization code + PKCE), service tokens (`client_credentials`) and delegated tokens (token exchange, RFC 8693). |
| **Resource Service** | A narrow domain with little business logic. Owns data or fronts an external provider, and validates tokens. `rag-documents` and `llm-client` are Resource Services. |
| **Orchestration Service** | Implements a product's backend: validates tokens and orchestrates calls to Resource Services on behalf of a user, through token exchange. |

Neither `auth` nor an Orchestration Service exists yet. Until `auth` does, the dev minter
([`tools/dev-minter`](tools/dev-minter/README.md)) issues the tokens on dev; until an Orchestration
Service does, the console tool [`tools/guest-reply`](tools/guest-reply/README.md) plays that role for
the one product scenario — answering a guest from a guidebook — as a service-token caller.

## How a request reaches a service

```
browser / caller → CloudFront → API Gateway → nginx (on the instance) → <svc>:8080
```

The gateway applies global throttling and adds a static `x-origin-secret` header; nginx checks that
header, applies a per-IP `limit_req`, stamps `X-Request-ID` and resolves the service by name on the
shared `backbone` Docker network. **The gateway does not authenticate** — every service validates
the JWT itself, offline, against cached JWKS.

On `dev` there is no gateway and no nginx: each service publishes its own port on the host
(`HOST_PORT` — `rag-documents` 8080, `llm-client` 8081), callers set `X-Request-ID` themselves, and
the services fetch their JWKS from the dev minter on `backbone`. A service behaves identically either
way — no environment branches, and it compensates for nothing the perimeter would otherwise do. The
dev stack step by step is in the framework specification's "dev (local)".

## The contract every microservice satisfies

- The container listens on **8080** and is never published outside the instance.
- `API_BASE_URL = /api/<svc>` — the path segment is the service name, and so are the container name
  on `backbone` and the ECR repository name.
- Every route lives under that base path, **including `GET <API_BASE_URL>/health`**. The gateway
  routes by prefix and does not rewrite the path, so a route published at a bare `/health` is
  unreachable from outside and the deploy smoke check never gets to it.
- JWT is validated **offline** on every route except health, by the `holahost-auth` middleware.
- Errors use one envelope: `{"error": {"code", "message", "details"}}`.
- The service publishes an OpenAPI document and versions it in the repo.
- Compose uses `networks: [backbone]` (external) and `restart: unless-stopped`.

## Two web stacks, as equals

A service is served by one of two stacks, and the platform prefers neither:

| `WEB_STACK` | Web framework | Persistence | Migrations |
|---|---|---|---|
| `fastapi` | FastAPI | SQLAlchemy Core | Alembic |
| `django` | Django REST Framework | Django ORM | Django's migrations |

Both sit behind the same ports and publish the same contract; an image is built for one and carries
nothing of the other. A service chooses its stack once, and that stack's tool migrates its
databases for their whole life. In a service every part of one stack lies beside its peer, under
the parallel name. Everything a service reuses supports both: the libraries are framework-free
rules plus a binding per stack under the same names, the
[service template](templates/service/README.md) ships both wired end to end, and the shared make
targets and pipelines name no stack. `rag-documents` and `llm-client` each ship both.
The full account is in the framework specification's "Two web stacks behind one contract".

## The HTTP edge

The middleware stack is fixed by the platform (`holahost_http.edge_stack`) and is not a per-service
choice, nor a framework's — it is plain ASGI, in front of whichever stack serves:

```
RequestId → BodySize → Auth → RateLimit → routing
```

Each service declares *what* runs — its authentication middleware, rate limiter, route-to-bucket map
and body cap — to its stack's `create_edge_app`; the builder decides the order. Why each position is
load-bearing, and why these are middleware rather than something written inside a framework, is in
[`libs/holahost-http`](libs/holahost-http/README.md).

**Observability is one structured log event per request**, successful or not — there is no metrics
agent and no Prometheus in the topology:

```
op_completed { request_id, client_id, sub, route, outcome, duration_ms, error_reason? }
```

`outcome` is the identity of a refusal; every CloudWatch filter matches on it. A service adds its own
fields through an allowlist — see [`libs/holahost-observability`](libs/holahost-observability/README.md).

## Shared libraries

Consumed as Poetry path dependencies; they are not published to an index. Two layers: the rules,
which import no web framework and no ORM, and their bindings to the two stacks, which export the
same names for the same roles. Dependencies run one way: `observability → http → auth`; `db` depends
on none of them; a binding depends only on the rules it binds, never on the other stack's.

The rules — both stacks run this code:

| Library | What it provides |
|---|---|
| [`holahost-observability`](libs/holahost-observability/README.md) | JSON logger, field allowlist, the `op_completed` core, free-text scrubber |
| [`holahost-http`](libs/holahost-http/README.md) | Error envelope and `PlatformError`; the `X-Request-ID`, body-limit and rate-limit middleware and their order (`edge_stack`); the `RateLimiter` port and its in-memory implementation; the exception → answer mapping (`ErrorAnswers`); `web_stack`; a test client of neither framework |
| [`holahost-auth`](libs/holahost-auth/README.md) | Offline JWT validation middleware, `TokenContext`, `AuthConfig`, the caller read back from the ASGI scope |
| [`holahost-db`](libs/holahost-db/README.md) | The three storage-failure types and the driver-error classification, the `UnitOfWork` port, retry-on-conflict, the two Postgres identities, pool and timeout limits, app-role provisioning |

The bindings — a service's dependency group for a stack names its own:

| Library | Stack | What it binds |
|---|---|---|
| [`holahost-fastapi`](libs/holahost-fastapi/README.md) | `fastapi` | `holahost-http` and `holahost-auth` to FastAPI: `create_edge_app`, the exception handlers, `current_token`, the published error schemas |
| [`holahost-sqlalchemy`](libs/holahost-sqlalchemy/README.md) | `fastapi` | `holahost-db` to SQLAlchemy and Alembic: the engine, the unit of work, `translate_db_errors`, RLS binding and the startup guard, Alembic's environment |
| [`holahost-django`](libs/holahost-django/README.md) | `django` | all three to Django, which is both a web framework and an ORM: `create_edge_app` and Django's settings built in code, the DRF exception handler, `current_token`; the unit of work on Django's connection, `translate_db_errors`, RLS binding and the startup guard |

To consume one, add a path dependency — a rule to `main`, a binding to its stack's group:
`holahost-http = { path = "../../../libs/holahost-http", develop = true }`.

## Layout

| Path | What lives there |
|---|---|
| `services/<svc>/` | A microservice: `backend/`, `Dockerfile`, compose files, `infra/`, `docs/openapi.json` |
| `libs/<lib>/` | Shared platform libraries |
| `tools/<tool>/` | Console and dev-only tools. Not deploy units — nothing goes to ECR or to an environment; the dev minter builds a local image for the dev stack |
| `templates/service/` | The skeleton a new service is copied from |
| `infra/modules/` | Terraform modules the services' own roots call |
| `make/` | `common.mk`, the make targets every service includes, and the check `ci-image` runs inside each image — that it carries its own web stack and nothing of the other |

Service infrastructure lives in the service's own Terraform roots, **one directory per environment**
(`infra/common` for the ECR repository, `infra/envs/<env>` for secrets, log group and alarms) rather
than one root with workspaces: environments differ in which resources exist and who may touch them,
not only in variable values.

## Where this is designed to grow

Each extension has a trigger rather than a date: async work inside a service (a scenario stops
fitting the gateway's 30-second ceiling), persistent rate-limit counters (a second replica, or a
quota that becomes contractual), horizontal scaling, direct browser access to a Resource Service,
per-resource grants beyond owner-only, ORM-mapped aggregates in place of rows mapped by hand (a real
aggregate appears), and a platform-wide event
architecture (one domain fact gets a third consumer).
