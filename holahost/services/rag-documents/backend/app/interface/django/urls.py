"""This service's routes, relative to its base path.

`holahost_django.urls`, the platform's root URL configuration, mounts every one of them
under `API_BASE_URL` — here they are spelt without it, the way the FastAPI stack's routers
are.

No trailing slashes and no `<uuid:...>` converter, both to answer as the published contract
does: the paths are the ones in `docs/openapi.json`, and a malformed document id is a
refused field (`views._document_id`), not a route that does not exist.
"""

from __future__ import annotations

from django.urls import path

from interface.django.health import HealthView
from interface.django.views import DocumentSearchView, DocumentsView, DocumentView

urlpatterns = [
    path("health", HealthView.as_view()),
    path("documents", DocumentsView.as_view()),
    path("documents/<str:document_id>", DocumentView.as_view()),
    path("documents/<str:document_id>/search", DocumentSearchView.as_view()),
]
