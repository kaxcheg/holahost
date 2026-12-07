"""The FastAPI stack's process entrypoint: secrets -> Settings -> logging -> app, in that
order. Exposes `app` at module level; `scripts/asgi.py` — what uvicorn is pointed at —
imports it when the image was built for this stack.

The same sequence as `bootstrap_django.py`, less the one step that is Django's own.
"""

from __future__ import annotations

import time

from fastapi import FastAPI
from holahost_sqlalchemy import assert_rls_is_enforced

from config.logging import configure_logging, log_event
from interface.fastapi.app import create_app
from interface.fastapi.dependencies import get_engine, get_settings
from scripts.startup import fetch_password_if_needed, load_embedding_model


def bootstrap() -> FastAPI:
    fetch_password_if_needed()
    configure_logging()

    start = time.monotonic()
    get_settings()  # fail fast on missing/invalid config before touching anything else
    # get_engine() builds the one process-wide pool; the guard spends one query on it.
    # Owner isolation here has exactly one enforcement point — the RLS policies the
    # migrations applied — so a role that bypasses them serves every other owner's rows
    # while every test still passes.
    assert_rls_is_enforced(get_engine())
    load_embedding_model()
    load_ms = (time.monotonic() - start) * 1000

    app = create_app()
    log_event("startup_completed", duration_ms=load_ms)
    return app


app = bootstrap()
