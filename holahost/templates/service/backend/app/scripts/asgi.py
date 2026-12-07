"""The one ASGI target — `uvicorn scripts.asgi:app` — for whichever web stack the image
was built for.

The service is served by one of two stacks, as equals: FastAPI over SQLAlchemy
(`bootstrap_fastapi.py`) or Django REST Framework over Django ORM (`bootstrap_django.py`).
The image's `WEB_STACK` says which — the Dockerfile's build argument installs that stack's
dependencies and sets the variable — and this module is the only place the choice is read
at start: the container's command, the compose file and the deploy pipeline all name
`scripts.asgi:app` and never a stack.

Imported by name rather than both at once, and that is not tidiness: an image carries one
stack's dependencies, so the other entry point's import would fail.

Started outside an image, the variable has to be given: `WEB_STACK=django uvicorn
scripts.asgi:app`. Neither stack is assumed.
"""

from __future__ import annotations

from importlib import import_module

from holahost_http import ASGIApp, WebStack, web_stack

_ENTRY_POINTS = {
    WebStack.FASTAPI: "scripts.bootstrap_fastapi",
    WebStack.DJANGO: "scripts.bootstrap_django",
}

app: ASGIApp = import_module(_ENTRY_POINTS[web_stack()]).app
