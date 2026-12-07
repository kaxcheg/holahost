"""Running the service's elevated entry points the way they are run — as processes.

`python -m scripts.migrate`, the deploy's migration step, and the two development command
lines beside it (`scripts.alembic_manage`, `scripts.django_manage`), each in a subprocess
with the superuser's variables in its environment. A subprocess rather than a call, for two
reasons that are the same reason: each is a one-off process where it really runs, and the
Django ones set Django up — once per process, with the *superuser's* connection — which the
test process must stay free to do with the application's.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def superuser_env(superuser_dsn: str, *, database: str | None = None) -> dict[str, str]:
    """The variables the elevated entry points read, pointed at a test container.

    `POSTGRES_SUPERUSER`/`POSTGRES_SUPERUSER_PASSWORD`, not `POSTGRES_USER`/`POSTGRES_PASSWORD`:
    migrations and role provisioning are elevated operations and read the superuser pair —
    the plain pair means the application's own, unprivileged identity everywhere in this
    service, and testcontainers' default connection is the superuser.

    :param database: Another database of the same server; the DSN's own when omitted.
    """
    parts = urlsplit(superuser_dsn)
    assert parts.username and parts.password and parts.hostname and parts.port
    return {
        "POSTGRES_SUPERUSER": parts.username,
        "POSTGRES_SUPERUSER_PASSWORD": parts.password,
        "POSTGRES_DB": database or parts.path.lstrip("/"),
        "POSTGRES_HOST": parts.hostname,
        "POSTGRES_PORT": str(parts.port),
    }


def _run(module: str, *arguments: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run `python -m <module> <arguments>`, whatever its outcome.

    From `backend/`, with `app/` on the path, as the image's `PYTHONPATH` has it. The
    directory is otherwise irrelevant: neither tool finds its migrations by it.
    """
    # The module is one of this service's own and the interpreter is this one: nothing here
    # is input.
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", module, *arguments],
        cwd=_BACKEND_ROOT,
        env={**os.environ, **env, "PYTHONPATH": "app"},
        capture_output=True,
        text=True,
        check=False,
    )


def migrate_process(
    *, web_stack: str, superuser_dsn: str, database: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `python -m scripts.migrate` for `web_stack`, whatever its outcome."""
    return _run(
        "scripts.migrate",
        env={**superuser_env(superuser_dsn, database=database), "WEB_STACK": web_stack},
    )


def run_migrate(*, web_stack: str, superuser_dsn: str, database: str | None = None) -> str:
    """Run the migration step for `web_stack`, expecting it to succeed; return its output.

    :raises AssertionError: the step exited non-zero; its output is the message.
    """
    result = migrate_process(web_stack=web_stack, superuser_dsn=superuser_dsn, database=database)
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"scripts.migrate ({web_stack}) failed:\n{output}"
    return output


def manage_process(
    tool: str, *arguments: str, superuser_dsn: str
) -> subprocess.CompletedProcess[str]:
    """Run a migration tool's own command — `python -m scripts.<tool>_manage <arguments>` —
    whatever its outcome.

    :param tool: `"alembic"` or `"django"`: the two command lines are peers and are run
        the same way.
    """
    return _run(f"scripts.{tool}_manage", *arguments, env=superuser_env(superuser_dsn))
