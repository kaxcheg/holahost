# syntax=docker/dockerfile:1
# The build context MUST be the git repo root (the parent of holahost/), not holahost/ itself and
# not this directory: `.tool-versions` lives at that root and is the single source of tool versions
# for local dev, Docker and CI, while backend/pyproject.toml's Poetry path dependency on
# ../../../libs/holahost-auth needs holahost/libs/ reachable too. Only the repo root reaches both.
# Build from there:
#   docker build -f holahost/services/<svc>/Dockerfile \
#     --build-arg PYTHON_VERSION=$(awk '$1=="python"{print $2}' .tool-versions) -t <svc>:dev .
#
# PYTHON_VERSION has no default on purpose: it is what FROM below resolves to, before any RUN or
# COPY runs, so Docker cannot read it out of .tool-versions the way the poetry install below does —
# that only works once a shell exists inside an already-pulled stage. A default here would drift
# from .tool-versions the moment that file changes. Every real caller (make, CI) passes
# --build-arg explicitly, and a bare `docker build` without it fails loudly instead of quietly
# building a stale Python version.
ARG PYTHON_VERSION

# WEB_STACK — which of the platform's two web stacks this image serves: `fastapi` (FastAPI over
# SQLAlchemy and Alembic) or `django` (Django REST Framework over Django ORM and Django's
# migrations). They are equals: both sit behind the same ports and publish the same contract
# (docs/openapi.json), each is a Poetry group of its own, and the image carries one.
#
# The line below has no value on purpose: which stack this service's environments run is the
# service's decision, and the template does not make it. Write it here — `ARG WEB_STACK=fastapi`
# or `ARG WEB_STACK=django` — because that value is what the deploy pipeline builds, since
# `build-push-image` passes no WEB_STACK. The container's command, the compose file and the
# pipeline name no stack at all. A commit rather than a pipeline variable on purpose: an image
# is built once per commit and promoted by digest, so a stack chosen outside the commit would
# be ignored for any commit that already has an image.
#
# Chosen once: a database is migrated by one stack's tool for its whole life. Changing this
# line for environments that already have a database is not a deploy — the new image's
# migration step fails on the tables that are there — but a manual procedure (the framework
# specification, "Two web stacks behind one contract").
#
# `--build-arg WEB_STACK=<stack>` builds either stack without touching that line — what
# `make dev-up WEB_STACK=<stack>` and `make ci-image` (which builds both) do.
#
# Declared here, before the first FROM, so the value has one home; each stage that reads it
# re-declares it without a value and inherits this one.
ARG WEB_STACK

FROM python:${PYTHON_VERSION}-slim AS builder
# Same root name as the runtime stage below, deliberately — not /build: holahost-auth's editable
# install (see the comment at its COPY below) bakes whatever absolute path it's installed FROM
# into a .pth file, which then gets copied byte-for-byte into the runtime stage's venv. If this
# stage used a different root, that literal path (/build/...) would leak into the shipped runtime
# image as a directory that has to exist there too, despite meaning nothing at runtime — a real
# stray artifact, not just a naming mismatch. Using /app in both stages means the .pth already
# points where the runtime stage puts everything else, so nothing extra has to exist.
WORKDIR /app
COPY .tool-versions ./
RUN pip install --no-cache-dir "poetry==$(awk '$1=="poetry"{print $2}' .tool-versions)" \
 && poetry config virtualenvs.in-project true
# Copied at the SAME nested depth as on disk (../../../libs/holahost-* is relative to
# backend/pyproject.toml's own location) so the Poetry path dependencies resolve inside the
# image. All the libraries, whichever stack is being built: they path-depend on one another,
# and what gets installed is decided by the Poetry group below, not by what is on disk.
COPY holahost/libs/ /app/holahost/libs/
COPY holahost/services/<svc>/backend/pyproject.toml holahost/services/<svc>/backend/poetry.lock \
     /app/holahost/services/<svc>/backend/
WORKDIR /app/holahost/services/<svc>/backend
RUN poetry install --only main --no-interaction --no-ansi --no-root
# Each stack's dependencies are a Poetry group named as `WEB_STACK` names it, installed on top
# of the layer above rather than instead of it: `main` is what both stacks share — the domain's
# and the framework-free platform libraries' dependencies — so both images reuse that one
# cached layer, and each carries its own stack and nothing of the other. An unknown value — or
# none, while the line at the top has not been given one — stops the build here: an image that
# quietly served some stack under a misspelt name would be found out in production.
ARG WEB_STACK
RUN case "$WEB_STACK" in \
      fastapi|django) poetry install --only "main,$WEB_STACK" --no-interaction --no-ansi --no-root ;; \
      *) echo "WEB_STACK must be 'fastapi' or 'django', got '$WEB_STACK' — set this service's stack on the ARG WEB_STACK line of its Dockerfile, or pass --build-arg WEB_STACK=<stack>" >&2; exit 1 ;; \
    esac

FROM python:${PYTHON_VERSION}-slim AS runtime

# WEB_STACK is baked into the image, not left to the environment it runs in: what the image
# can serve was decided when its dependencies were installed, so the variable that picks the
# entry point (`scripts/asgi.py`) and the migration tool (`scripts/migrate.py`) has to travel
# with them. An `.env` could only ever contradict it.
ARG WEB_STACK
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    WEB_STACK=${WEB_STACK}
WORKDIR /app
COPY --from=builder /app/holahost/services/<svc>/backend/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
# The platform libraries are Poetry `develop = true` path dependencies: installed editable,
# so site-packages/holahost_*.pth point at the literal builder-stage paths
# (/app/holahost/libs/..., same root as this stage — see the builder stage's own comment
# above) instead of vendoring the modules — those paths must exist here too, at the exact
# same locations, or the imports fail at runtime.
COPY holahost/libs/ /app/holahost/libs/
# The whole of the service's code, the same in both images — both stacks' storage and
# migrations included (app/infrastructure/db/sqlalchemy/, app/infrastructure/db/django/):
# each image runs only its own, but they are a few kilobytes, and one file list for both
# stacks is one less thing to get wrong.
COPY holahost/services/<svc>/backend/app/ /app/

# The path comes from `interface.http.api_base`, the same module both stacks mount every
# route under, rather than a third hand-written copy of the literal. A bare `/health` here would
# be a 404, leaving the container permanently `unhealthy` — urlopen raises HTTPError on 404, so
# the probe exits non-zero on every attempt — while the service itself answers fine.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "from interface.http.api_base import API_BASE_URL; import urllib.request as u; u.urlopen(f'http://localhost:8080{API_BASE_URL}/health', timeout=3)" || exit 1

# `scripts.asgi`, not a stack's own entry point: it imports the one WEB_STACK names.
CMD ["python", "-m", "uvicorn", "scripts.asgi:app", "--host", "0.0.0.0", "--port", "8080"]
