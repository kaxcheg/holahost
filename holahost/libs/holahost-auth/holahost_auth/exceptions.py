"""Exceptions raised by holahost-auth, and the two errors its middleware answers with.

Two pairs, kept apart on purpose. ``AuthenticationError`` and ``JwksUnavailableError`` are
what validation raises: each carries a ``reason``, which is for the log. ``UnauthorizedError``
and ``AuthenticationUnavailableError`` are what a caller is told: platform errors, written in
the platform's envelope, each with one fixed message — so the reason has no path to a
response body.
"""

from holahost_http import PlatformError


class UnauthorizedError(PlatformError):
    """What a caller whose token failed validation is told — ``401``, and nothing about why.

    One identity for every ``AuthenticationError``: a missing token, a bad signature and an
    expired one must look alike from outside.
    """

    def __init__(self) -> None:
        super().__init__("unauthorized")


class AuthenticationUnavailableError(PlatformError):
    """What a caller is told when no token can be validated at all — ``503``.

    The wire identity of ``JwksUnavailableError``, and distinct from ``UnauthorizedError``
    for the same reason: the caller's token may be perfectly good.
    """

    def __init__(self) -> None:
        super().__init__("authentication unavailable")


class AuthenticationError(Exception):
    """A JWT failed validation, for any reason.

    Every failure mode below maps to the same HTTP reaction — 401 with no
    reason disclosed in the response body — so one type is correct: a type
    exists only where the caller reacts differently. `reason` is for logging
    only, never for the response body.

    :param reason: Human-readable cause, logged by the caller.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class JwksUnavailableError(Exception):
    """The JWKS endpoint could not be reached or returned an unusable response.

    Kept distinct from `AuthenticationError`: a JWKS outage/misconfiguration
    is an infrastructure failure that would reject *every* otherwise-valid
    token, not a per-request validation failure — it must not be reported to
    callers as "invalid credentials" (401), which would mask a real incident
    as what looks like a wave of bad tokens. Maps to 503, not 401.

    :param reason: Human-readable cause, logged by the caller.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
