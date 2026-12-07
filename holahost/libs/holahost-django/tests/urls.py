"""The test application's routes, relative to its base path — as a service writes them."""

from __future__ import annotations

from django.urls import path

from tests import views

urlpatterns = [
    path("health", views.Health.as_view()),
    path("whoami", views.WhoAmI.as_view()),
    path("too-large", views.TooLarge.as_view()),
    path("retry-later", views.RetryLater.as_view()),
    path("counted", views.Counted.as_view()),
    path("success", views.Success.as_view()),
    path("not-found", views.NotFound.as_view()),
    path("derived-not-found", views.DerivedNotFound.as_view()),
    path("unpublished", views.Unpublished.as_view()),
    path("domain-invariant", views.DomainInvariant.as_view()),
    path("boom", views.Boom.as_view()),
    path("validated", views.Validated.as_view()),
]
