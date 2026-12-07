"""How a Django REST Framework view gets its caller: read back from what the edge validated.

Bindings, not rules. The caller was validated by ``HolahostAuthMiddleware`` before Django
saw the request; everything here only reads the result back out of the ASGI scope, on
``holahost_auth.validated_token`` — the same function the FastAPI binding's
``current_token`` is built on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.http import HttpRequest
from holahost_auth import TokenContext, token_in_scope, validated_token
from holahost_http import Scope
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission
from rest_framework.request import Request

if TYPE_CHECKING:
    # For annotations only, and it has to stay that way: `rest_framework.views` reads the
    # DRF settings as it is imported, those settings name classes of this module, and an
    # import of it from here would find this module half-initialised.
    from rest_framework.views import APIView


def edge_scope(request: HttpRequest | Request) -> Scope:
    """The request's ASGI scope — where the edge left what it learned before Django ran.

    The request id, the timer and the validated caller are there, and it is what
    ``holahost_http``'s logging and error answers read: the one description of a request
    this stack shares with the FastAPI one, whose routes pass ``request.scope`` the same
    way. No body is touched.

    Raises:
        RuntimeError: the request carries no ASGI scope. A Holahost service is served over
            ASGI, behind ``create_edge_app``; under WSGI there is no edge at all, and so no
            caller to read.
    """
    # DRF's `Request` forwards unknown attributes to the Django request it wraps.
    scope: Scope | None = getattr(request, "scope", None)
    if scope is None:
        raise RuntimeError(
            "the request carries no ASGI scope — serve the application over ASGI, behind "
            "create_edge_app(); the platform's edge does not exist under WSGI"
        )
    return scope


def current_token(request: HttpRequest | Request) -> TokenContext:
    """The caller's validated ``TokenContext``, read from what the edge stored.

    The typed handle a view uses, and the peer of ``holahost_fastapi.current_token``. It
    never validates anything itself.

    Raises:
        RuntimeError: the route is not covered by ``HolahostAuthMiddleware`` (or is listed
            among its ``public_paths``). A wiring mistake, not a caller error — it must not
            be answered with 401, which would report a service defect as bad credentials.
    """
    return validated_token(edge_scope(request))


class EdgeTokenAuthentication(BaseAuthentication):
    """Hands DRF the caller the edge already validated — as both ``user`` and ``auth``.

    It authenticates nothing: no header is read and no token parsed here, which is what
    keeps validation in one place. The platform has no user model, so the caller *is* its
    token context, and that is what a view finds in ``request.auth``.

    Returns ``None`` when the edge left no caller, as DRF expects of an authenticator that
    does not apply; ``EdgeAuthenticated`` is what turns that into a refusal.
    """

    def authenticate(self, request: Request) -> tuple[TokenContext, TokenContext] | None:
        caller = token_in_scope(edge_scope(request))
        if caller is None:
            return None
        return caller, caller


class EdgeAuthenticated(BasePermission):
    """Fails closed on a view the edge did not authenticate.

    A view that needs no caller says so by clearing ``permission_classes`` — and its path
    must then be in the edge's ``public_paths`` too. One that kept this class and still got
    no caller is a wiring mistake: the route is missing from what the edge covers.

    Raises rather than returning ``False``: a refused permission is answered 401 or 403,
    which would report a service defect as the caller's bad credentials.
    """

    def has_permission(self, request: Request, view: APIView) -> bool:
        if request.auth is None:
            current_token(request)  # raises, naming the route
        return True
