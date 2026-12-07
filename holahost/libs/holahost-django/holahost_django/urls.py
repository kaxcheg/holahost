"""The root URL configuration of every Django-served Holahost service.

The platform's, not the service's, for the two things a service's own URL module could
only get wrong: every route mounted under the base path — one that forgets the prefix is
unreachable through the gateway, and for a health route that means the deploy's smoke
check never finds it — and the handlers for what Django answers by itself, bound here so
that a path no route matches is not answered with an HTML page.

``edge.service_settings`` names this module as ``ROOT_URLCONF``; a service passes it its
own URL module, whose paths are relative to the base path.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.urls import include, re_path

from holahost_django.edge import API_BASE_URL_SETTING, SERVICE_URLCONF_SETTING


def base_path_route(api_base_url: str) -> str:
    """The pattern every route of the service is mounted under: ``api_base_url``, to the
    letter.

    A regular expression of the escaped text rather than a ``path()`` route. The base path
    is a literal — the gateway forwards exactly these characters — while ``path()`` reads
    its argument as a template, where ``<name>`` captures a segment: a base path holding
    such characters would match any path of that shape and hand each view an argument it
    does not take.
    """
    return rf"^{re.escape(api_base_url.strip('/'))}/"


urlpatterns = [
    re_path(
        base_path_route(str(getattr(settings, API_BASE_URL_SETTING))),
        include(getattr(settings, SERVICE_URLCONF_SETTING)),
    )
]

handler400 = "holahost_django.error_handlers.bad_request"
handler403 = "holahost_django.error_handlers.permission_denied"
handler404 = "holahost_django.error_handlers.not_found"
handler500 = "holahost_django.error_handlers.server_error"
