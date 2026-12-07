"""The deploy's migration step — `python -m scripts.migrate` — for whichever web stack the
image was built for.

Each stack migrates the schema with its own tool: Alembic for the FastAPI stack, Django's
migrations for the Django stack. The image's `WEB_STACK` says which runs, so the deploy
pipeline, the Makefile and the runbook invoke this one command and never name a tool. The
step is the tool's own command and nothing more: `alembic_manage upgrade head`, or
`django_manage migrate`.

A database is migrated by one tool for its whole life, and neither tool reads the other's
record. Run against a database the other stack's tool built, the step meets tables it
believes it has yet to create, fails on the first and leaves them as they were. Moving an
environment to the other stack is a manual procedure: the runbook has it ("Web stack").

Runs from any directory: neither tool finds its migrations by it. Started outside an
image, the stack has to be named: `WEB_STACK=fastapi python -m scripts.migrate`.

ELEVATED: both tools connect as the bootstrap superuser (`POSTGRES_SUPERUSER`,
`POSTGRES_SUPERUSER_PASSWORD`), not as the application's role — creating extensions and
policies is superuser/owner-only, and the role those policies constrain must hold neither
privilege. Followed, in every caller, by `scripts.provision_app_role`.
"""

from __future__ import annotations

from collections.abc import Callable

from holahost_http import WebStack, web_stack

# Each tool's command line is imported inside its own function, not at the top: an image
# carries one stack's dependencies, so the other's import would fail.


def _migrate_with_alembic() -> None:
    from scripts import alembic_manage

    alembic_manage.main(["upgrade", "head"])


def _migrate_with_django() -> None:
    from scripts import django_manage

    django_manage.main(["migrate"])


_MIGRATIONS: dict[WebStack, Callable[[], None]] = {
    WebStack.FASTAPI: _migrate_with_alembic,
    WebStack.DJANGO: _migrate_with_django,
}


def main() -> None:
    _MIGRATIONS[web_stack()]()


if __name__ == "__main__":
    main()
