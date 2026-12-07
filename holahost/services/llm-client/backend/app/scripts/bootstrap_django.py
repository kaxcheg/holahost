"""The Django stack's process entrypoint: registry -> secrets -> logging -> settings and
keys -> Django -> app, in that order.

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
from interface.http.singletons import get_generation_provider, get_providers_repo, get_settings
from scripts.startup import fetch_secrets_if_needed


def bootstrap() -> ASGIApp:
    # The registry first, checked whole: the secrets fetched next are the ones it names, so a
    # broken one stops the start with its own error before any secret is asked for.
    get_providers_repo()
    fetch_secrets_if_needed()
    configure_logging()

    start = time.monotonic()
    # Fails fast on missing/invalid config before touching anything else — and is what Django
    # is then configured from.
    settings = get_settings()
    # The provider keys and the chat models built from them, for the same reason: an environment
    # missing a key stops here, not on the first generation.
    get_generation_provider()
    configure_django(settings)

    app = create_app()
    log_event("startup_completed", duration_ms=(time.monotonic() - start) * 1000)
    return app


app = bootstrap()
