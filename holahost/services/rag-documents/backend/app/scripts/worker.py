"""The one Celery target — `celery -A scripts.worker worker` — for whichever web stack the
image was built for. The compose file's `worker`; the peer of `scripts/asgi.py`, which
serves its `api`.

The worker is the application's image with another command (spec A-21), so it carries one
stack's dependencies and runs that stack's storage adapters: `worker_fastapi.py` over
SQLAlchemy, `worker_django.py` over Django ORM. The image's `WEB_STACK` says which, and this
module is the only place the choice is read: the compose file names `scripts.worker` and
never a stack.

Imported by name rather than both at once: an image carries one stack's dependencies, so the
other entry point's import would fail.
"""

from __future__ import annotations

from importlib import import_module

from celery import Celery
from holahost_http import WebStack, web_stack

_ENTRY_POINTS = {
    WebStack.FASTAPI: "scripts.worker_fastapi",
    WebStack.DJANGO: "scripts.worker_django",
}

app: Celery = import_module(_ENTRY_POINTS[web_stack()]).app
