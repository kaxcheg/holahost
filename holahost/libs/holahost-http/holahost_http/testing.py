"""Driving an ASGI application in a test, with neither web stack's own test client.

A test of something both stacks share — the edge's middleware, a service's contract — must
not be written with one stack's tools: it would then run only where that stack is installed,
and say nothing about the other. What is here needs ``httpx`` and the ASGI specification:

* ``AsgiClient`` — the calls a test makes, answered by the application in process;
* ``JsonRoutes`` — an application to put behind a middleware under test, where what is being
  tested is the middleware and any framework's application would only be in the way.

Test support, never imported by a serving process: ``httpx`` is a development dependency of
whoever tests, not of this package.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from typing import Any

import httpx

from holahost_http.asgi import ASGIApp, Receive, Scope, Send, send_json

BASE_URL = "http://testserver"


class AsgiClient:
    """Calls an ASGI application as an HTTP client would, one request at a time.

    Each call runs to completion on an event loop of its own, so a test stays an ordinary
    synchronous function. The answers are ``httpx.Response`` objects.

    Args:
        app: The application under test.
        raise_app_exceptions: ``True`` (default) lets an exception the application did not
            answer surface in the test, as a failure with its traceback. ``False`` turns it
            into the ``500`` a server would send — for a test of that very answer.
        headers: Sent with every request; a call's own ``headers`` add to them and win.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        raise_app_exceptions: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._app = app
        self._raise_app_exceptions = raise_app_exceptions
        self._headers = dict(headers or {})

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send one request; ``kwargs`` are ``httpx.AsyncClient.request``'s.

        A body given as a plain iterator of chunks is sent as one: streamed, with no
        ``Content-Length`` — which is how a test reaches the code that has to count.
        """
        content = kwargs.get("content")
        if (
            content is not None
            and not isinstance(content, str | bytes)
            and _is_sync_stream(content)
        ):
            kwargs["content"] = _as_async_stream(content)

        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(
                app=self._app, raise_app_exceptions=self._raise_app_exceptions
            )
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE_URL, headers=self._headers
            ) as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("OPTIONS", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


def _is_sync_stream(content: object) -> bool:
    return isinstance(content, Iterable) and not hasattr(content, "__aiter__")


async def _as_async_stream(chunks: Iterable[bytes]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


Handler = Callable[[Scope, bytes], object | Awaitable[object]]
"""A route of ``JsonRoutes``: the request's scope and its whole body in, JSON content out."""


class JsonRoutes:
    """An ASGI application of exact ``(method, path)`` routes, each answering ``200`` JSON.

    For a test whose subject stands in front of the application. A handler is given the
    scope — where a middleware leaves what it learned — and the body, read in full; what it
    returns is the answer. Anything unrouted is a bare ``404``.
    """

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], Handler] = {}

    def route(self, method: str, path: str) -> Callable[[Handler], Handler]:
        """Register the decorated handler for ``method path``."""

        def register(handler: Handler) -> Handler:
            self._routes[(method.upper(), path)] = handler
            return handler

        return register

    def get(self, path: str) -> Callable[[Handler], Handler]:
        return self.route("GET", path)

    def post(self, path: str) -> Callable[[Handler], Handler]:
        return self.route("POST", path)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        handler = self._routes.get((scope["method"], scope["path"]))
        if handler is None:
            await send_json(send, status=404, content={"detail": "Not Found"})
            return
        body = b""
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        answer = handler(scope, body)
        if inspect.isawaitable(answer):
            answer = await answer
        await send_json(send, status=200, content=answer)
