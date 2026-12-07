# Holahost

A property-management platform for short-term-rental hosts — calendar, pricing, guest communication
— built as a microservice monorepo on AWS: Docker Compose services on a shared network behind an API
Gateway, each one an independent deploy unit.

A service is served by one of two web stacks — FastAPI over SQLAlchemy, or Django REST Framework
over Django ORM — as equals: the platform's libraries, service template and pipelines support both
and prefer neither, and both existing services ship both behind one contract.

The architecture, the contract every microservice satisfies, the two stacks and the shared libraries
are described in [`holahost/README.md`](holahost/README.md).

## Layout

```
holahost/
  services/<svc>/     backend microservices
  libs/<lib>/         shared platform libraries (path dependencies, not published)
  tools/<tool>/       console and dev-only tools — not deploy units
  templates/service/  the skeleton a new service is copied from
  infra/modules/      Terraform modules the services' own roots call
  make/               make targets every service includes, and the per-image stack check
.github/  .pre-commit-config.yaml  .tool-versions  CONTRIBUTING.md
```

## What is here

| Component | State |
|---|---|
| The platform's rules, free of any web framework or ORM: [`holahost-observability`](holahost/libs/holahost-observability/README.md), [`holahost-http`](holahost/libs/holahost-http/README.md), [`holahost-auth`](holahost/libs/holahost-auth/README.md), [`holahost-db`](holahost/libs/holahost-db/README.md) | implemented |
| Their bindings to the two web stacks: [`holahost-fastapi`](holahost/libs/holahost-fastapi/README.md) and [`holahost-sqlalchemy`](holahost/libs/holahost-sqlalchemy/README.md); [`holahost-django`](holahost/libs/holahost-django/README.md) | implemented |
| [`rag-documents`](holahost/services/rag-documents/README.md) — document ingestion and vector search | implemented on both stacks, with CI/CD and Terraform |
| [`templates/service`](holahost/templates/service/README.md) — new-service skeleton, both stacks wired end to end | implemented |
| `infra/modules` — `service-ecr`, `service-observability` | implemented |
| [`llm-client`](holahost/services/llm-client/README.md) — facade over external LLM providers | implemented on both stacks, with CI/CD and Terraform |
| [`guest-reply`](holahost/tools/guest-reply/README.md) — console orchestrator | implemented, with CI |
| [`dev-minter`](holahost/tools/dev-minter/README.md) — dev-only token minter and JWKS, until `auth` exists | implemented, with CI |
| `auth` — JWT issuer; platform Terraform root; web frontend | designed, not built |

Nothing here is deployed yet: the Terraform roots describe infrastructure that has not been applied
outside local development.

## Getting started

Toolchain versions are pinned in `.tool-versions` (Python, Poetry, Terraform) and are the same ones
the Docker images and CI use.

```bash
make hooks-install                      # one-time: install the pre-commit and commit-msg hooks

cd holahost/services/rag-documents
cp infra/envs/dev/.env.example infra/envs/dev/.env   # once per service
make dev-up                             # build, migrate, start the service and its Postgres
make ci-local                           # what CI runs: hooks, tests, the OpenAPI contract check
```

The local stack end to end — the dev minter for tokens, `rag-documents` on `:8080`, `llm-client` on
`:8081` (a real `ANTHROPIC_API_KEY` in its `.env` to generate), and `guest-reply` answering from a
guidebook — is in [`holahost/tools/guest-reply`](holahost/tools/guest-reply/README.md), "Running it
locally".

Each service documents its own operation in `docs/runbook.md` — deploying from scratch, verifying,
upgrading, rolling back, rotating secrets.

## Conventions

Branching, commit format, merge strategy, naming and the hook set are in
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

MIT — see [`LICENSE`](LICENSE).
