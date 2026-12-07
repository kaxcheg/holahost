"""How a FastAPI route gets its caller: a dependency over what the edge validated."""

from __future__ import annotations

from fastapi import Request
from holahost_auth import TokenContext, validated_token


def current_token(request: Request) -> TokenContext:
    """FastAPI dependency returning the caller's validated ``TokenContext``.

    The peer of ``holahost_django.current_token``, and like it a reader, not a validator:
    it returns what ``HolahostAuthMiddleware`` put in the request scope. Annotate a route
    parameter ``Annotated[TokenContext, Depends(current_token)]`` and get the context, with
    none of the "did auth actually run for this route?" ambiguity a second validation path
    would reintroduce.

    Raises:
        RuntimeError: the route is not covered by ``HolahostAuthMiddleware`` (or is listed
            among its ``public_paths``). A wiring mistake, not a caller error — it must not
            be answered with 401, which would report a service defect as bad credentials.
    """
    return validated_token(request.scope)
