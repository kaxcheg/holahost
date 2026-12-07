"""This service's Django app, and what Django's settings say about it. No peer next door:
SQLAlchemy has no notion of an app."""

from __future__ import annotations

from django.apps import AppConfig

DJANGO_APP = "infrastructure.db.django"
"""The entry for `INSTALLED_APPS` — this package's dotted path."""

DJANGO_APP_LABEL = "rag_documents"
"""What Django knows this app by: the name its migrations are recorded and depend on each
other under."""


class RagDocumentsConfig(AppConfig):
    name = DJANGO_APP
    # Set rather than left to Django's default, which is the last segment of the package
    # path: `django` would be the label of every service laid out like this one.
    label = DJANGO_APP_LABEL
