"""This service's routes, relative to its base path.

`holahost_django.urls`, the platform's root URL configuration, mounts every one of them
under `API_BASE_URL` — here they are spelt without it, the way the FastAPI stack's routers
are. No trailing slashes: the paths are the ones in `docs/openapi.json`.
"""

from __future__ import annotations

from django.urls import path

from interface.django.health import HealthView
from interface.django.views import GenerateView

urlpatterns = [
    path("health", HealthView.as_view()),
    path("generate", GenerateView.as_view()),
]
