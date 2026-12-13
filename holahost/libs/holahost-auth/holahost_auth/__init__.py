"""holahost-auth: offline JWT validation for Holahost services, whichever web stack serves.

The validation and the ASGI middleware that runs it before routing know no web framework.
How a route gets its caller is each stack's own idiom, and lives in that stack's library —
``current_token`` of ``holahost_fastapi`` and of ``holahost_django`` — both built on
``validated_token`` here.
"""

from holahost_auth.config import AuthConfig
from holahost_auth.context import TokenContext
from holahost_auth.exceptions import (
    AuthenticationError,
    AuthenticationUnavailableError,
    JwksUnavailableError,
    UnauthorizedError,
)
from holahost_auth.middleware import (
    TOKEN_SCOPE_KEY,
    HolahostAuthMiddleware,
    token_in_scope,
    validated_token,
)

__all__ = [
    "TOKEN_SCOPE_KEY",
    "AuthConfig",
    "AuthenticationError",
    "AuthenticationUnavailableError",
    "HolahostAuthMiddleware",
    "JwksUnavailableError",
    "TokenContext",
    "UnauthorizedError",
    "token_in_scope",
    "validated_token",
]
