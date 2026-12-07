"""holahost-fastapi: the platform's HTTP rules, bound to FastAPI.

One of the two web bindings, the peer of ``holahost_django``'s: what a service needs to
serve its contract from FastAPI on the rules ``holahost_http`` and ``holahost_auth`` state
for both — the edge in front of the application, the exception mapping behind it, and a
route's typed handle on its caller. The two bindings export the same names for the same
roles: ``create_edge_app``, ``current_token``.

``holahost_fastapi.error_schemas`` is deliberately absent from this namespace: a service
imports the models it publishes by name, from that module.
"""

from holahost_fastapi.auth import current_token
from holahost_fastapi.edge import create_edge_app
from holahost_fastapi.error_handlers import register_error_handlers
from holahost_fastapi.security import BEARER_SCHEME_NAME, bearer_scheme

__all__ = [
    "BEARER_SCHEME_NAME",
    "bearer_scheme",
    "create_edge_app",
    "current_token",
    "register_error_handlers",
]
