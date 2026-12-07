"""The FastAPI stack's process entrypoint: registry -> secrets -> logging -> settings and
keys -> app, in that order.

Exposes `app` at module level; `scripts/asgi.py` — what uvicorn is pointed at — imports it
when the image was built for this stack.

The same sequence as `bootstrap_django.py`, less the one step that is Django's own.
"""

from __future__ import annotations

import time

from fastapi import FastAPI

from config.logging import configure_logging, log_event
from interface.fastapi.app import create_app
from interface.http.singletons import get_generation_provider, get_providers_repo, get_settings
from scripts.startup import fetch_secrets_if_needed


def bootstrap() -> FastAPI:
    # The registry first, checked whole: the secrets fetched next are the ones it names, so a
    # broken one stops the start with its own error before any secret is asked for.
    get_providers_repo()
    fetch_secrets_if_needed()
    configure_logging()

    start = time.monotonic()
    get_settings()  # fail fast on missing/invalid config before touching anything else
    # The provider keys and the chat models built from them, for the same reason: an environment
    # missing a key stops here, not on the first generation.
    get_generation_provider()

    app = create_app()
    log_event("startup_completed", duration_ms=(time.monotonic() - start) * 1000)
    return app


app = bootstrap()
