"""Which web stack this process serves — FastAPI over SQLAlchemy, or Django REST Framework
over Django ORM.

The two are equals: a service may ship either or both, behind the same ports and the same
published contract, and nothing on the platform treats one as the default. An image is
built for exactly one of them: the Dockerfile's ``WEB_STACK`` build argument installs that
stack's dependencies and bakes the same name into the image's environment. Everything that
has to differ at run time — which ASGI application uvicorn serves, which migration tool the
deploy runs — reads it from there through this one function, so the deploy pipeline, the
compose file and the Makefile never name a stack.

Here rather than in each service: the variable's name and its two values are a platform
contract, and a service that spelt either differently would be switched by a flag the
pipeline does not set.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum

WEB_STACK_VARIABLE = "WEB_STACK"


class WebStack(StrEnum):
    FASTAPI = "fastapi"
    DJANGO = "django"


def web_stack(environ: Mapping[str, str] | None = None) -> WebStack:
    """The stack named by ``WEB_STACK``.

    There is no default. An image always carries the variable; outside one — a test run, a
    script started from a checkout — whoever starts the process says which stack they mean.
    A stack assumed when nothing was said would be the platform preferring one of the two.

    Raises:
        RuntimeError: the variable is unset, or names something that is not a stack.
            Refused rather than guessed: a guess would start a stack nobody asked for, and
            run its migration tool against the database.
    """
    source = os.environ if environ is None else environ
    expected = ", ".join(stack.value for stack in WebStack)
    raw = source.get(WEB_STACK_VARIABLE)
    if raw is None:
        raise RuntimeError(
            f"{WEB_STACK_VARIABLE} is not set — say which web stack this process serves: "
            f"{expected}"
        )
    try:
        return WebStack(raw)
    except ValueError:
        raise RuntimeError(
            f"{WEB_STACK_VARIABLE}={raw!r} names no web stack — expected one of: {expected}"
        ) from None
