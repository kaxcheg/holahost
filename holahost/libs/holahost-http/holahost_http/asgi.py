"""ASGI as the platform's edge needs it: the protocol's types, and the little done by hand.

The edge is written against the ASGI specification and nothing else. That is what lets the
same four middleware stand in front of a FastAPI application and a Django one alike, and it
is why no framework's helpers appear here: a helper borrowed from one of them would make that
framework a dependency of the other's image. What the edge needs of the protocol — read a
request header, set a response header, answer with JSON — is small enough to state in full.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_HEADER_ENCODING = "latin-1"
STATE_KEY = "state"


class Middleware:
    """A middleware class and the arguments it is built with — all but the application.

    The application it wraps is not known where a service states *what* runs; it is supplied
    where the stack is assembled, which is where *when* is decided (``edge_stack``). A stack's
    binding turns the list into whatever its framework takes: ``holahost_fastapi`` hands it to
    FastAPI, ``holahost_django`` wraps Django's ASGI application in it.
    """

    def __init__(self, cls: Callable[..., ASGIApp], /, *args: Any, **kwargs: Any) -> None:
        self.cls = cls
        self.args = args
        self.kwargs = kwargs

    def __repr__(self) -> str:
        arguments = [repr(arg) for arg in self.args]
        arguments += [f"{name}={value!r}" for name, value in self.kwargs.items()]
        name = getattr(self.cls, "__name__", repr(self.cls))
        return f"Middleware({', '.join([name, *arguments])})"


def request_state(scope: Scope) -> dict[str, Any]:
    """What the edge has recorded about this request, created on first use.

    ``scope["state"]`` is the one place every layer can reach: the middleware write the
    request id, the timer and the validated caller there, and a route — whichever framework
    runs it — reads them back from its own request object's scope.
    """
    state: dict[str, Any] = scope.setdefault(STATE_KEY, {})
    return state


def request_header(scope: Scope, name: str) -> str | None:
    """The first value of request header ``name``, matched case-insensitively; else ``None``."""
    wanted = name.lower().encode(_HEADER_ENCODING)
    for raw_name, raw_value in scope["headers"]:
        if raw_name.lower() == wanted:
            value: str = raw_value.decode(_HEADER_ENCODING)
            return value
    return None


def set_response_header(message: Message, name: str, value: str) -> None:
    """Set ``name`` on an ``http.response.start`` message, replacing any value it had."""
    wanted = name.lower().encode(_HEADER_ENCODING)
    kept = [
        (raw_name, raw_value)
        for raw_name, raw_value in message.get("headers", ())
        if raw_name.lower() != wanted
    ]
    message["headers"] = [*kept, (wanted, value.encode(_HEADER_ENCODING))]


async def send_json(
    send: Send,
    *,
    status: int,
    content: object,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Answer the request with ``content`` as a JSON body, complete in one go.

    Raises:
        ValueError: ``content`` holds a float JSON cannot carry (NaN, infinity).
    """
    body = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    raw_headers = [
        (name.lower().encode(_HEADER_ENCODING), value.encode(_HEADER_ENCODING))
        for name, value in (headers or {}).items()
    ]
    raw_headers += [
        (b"content-length", str(len(body)).encode(_HEADER_ENCODING)),
        (b"content-type", b"application/json"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})
