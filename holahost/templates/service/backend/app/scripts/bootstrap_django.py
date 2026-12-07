"""The Django stack's process entrypoint: secrets -> logging -> settings -> Django -> guards
-> app, in that order.

Exposes `app` at module level; `scripts/asgi.py` — what uvicorn is pointed at — imports it
when the image was built for this stack.

The same sequence as `bootstrap_fastapi.py`, with one step more: Django is set up from
the validated `Settings` before the application is built on it. Django's own settings are
therefore never read from the environment — there is no settings module — and the password
it connects with is the one the secrets step fetched.
"""

from __future__ import annotations

import time

from holahost_http import ASGIApp

from config.logging import configure_logging, log_event
from interface.django.app import configure_django, create_app
from interface.http.singletons import get_settings
from scripts.startup import fetch_secrets_if_needed


def bootstrap() -> ASGIApp:
    fetch_secrets_if_needed()
    configure_logging()

    start = time.monotonic()
    # Fails fast on missing/invalid config before touching anything else — and is what Django
    # is then configured from.
    settings = get_settings()
    configure_django(settings)

    # Startup guards go here: anything whose failure would otherwise be invisible until a
    # request hits it, and which one query or one check can rule out.
    # `holahost_django.assert_rls_is_enforced()` is the usual one for a service whose
    # isolation rests on row-level security — and `bootstrap_fastapi.py` owes the same
    # guard, by the same name, from `holahost_sqlalchemy`.

    app = create_app()
    log_event("startup_completed", duration_ms=(time.monotonic() - start) * 1000)
    return app


app = bootstrap()
