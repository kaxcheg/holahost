"""The Django stack's process entrypoint: secrets -> Settings -> logging -> Django -> app,
in that order. Exposes `app` at module level; `scripts/asgi.py` — what uvicorn is pointed
at — imports it when the image was built for this stack.

The same sequence as `bootstrap_fastapi.py`, with one step more: Django is set up from
the validated `Settings` before anything else touches it. Django's own settings are
therefore never read from the environment — there is no settings module — and the password
it connects with is the one the first step fetched.
"""

from __future__ import annotations

import time

from holahost_django import assert_rls_is_enforced
from holahost_http import ASGIApp

from config.logging import configure_logging, log_event
from interface.django.app import configure_django, create_app
from interface.http.singletons import get_settings
from scripts.startup import fetch_password_if_needed, load_embedding_model


def bootstrap() -> ASGIApp:
    fetch_password_if_needed()
    configure_logging()

    start = time.monotonic()
    # Fails fast on missing/invalid config before touching anything else — and is what
    # Django is then configured from.
    configure_django(get_settings())
    # The guard spends one query on the pool Django just described. Owner isolation here
    # has exactly one enforcement point — the RLS policies the migrations applied — so a
    # role that bypasses them serves every other owner's rows while every test still passes.
    assert_rls_is_enforced()
    load_embedding_model()
    load_ms = (time.monotonic() - start) * 1000

    app = create_app()
    log_event("startup_completed", duration_ms=load_ms)
    return app


app = bootstrap()
