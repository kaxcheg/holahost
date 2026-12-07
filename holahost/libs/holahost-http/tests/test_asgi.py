"""The little of ASGI the edge does by hand — stated in full here, borrowed from no framework."""

from __future__ import annotations

import json

import pytest

from holahost_http.asgi import (
    ASGIApp,
    Message,
    Middleware,
    Receive,
    Scope,
    Send,
    request_header,
    request_state,
    send_json,
    set_response_header,
)
from holahost_http.testing import AsgiClient, JsonRoutes


def _scope(*headers: tuple[bytes, bytes]) -> Scope:
    return {"type": "http", "method": "GET", "path": "/", "headers": list(headers)}


class TestRequestHeader:
    def test_the_name_is_matched_whatever_its_case(self) -> None:
        scope = _scope((b"X-Request-ID", b"abc"))

        assert request_header(scope, "x-request-id") == "abc"
        assert request_header(scope, "X-REQUEST-ID") == "abc"

    def test_the_first_of_a_repeated_header_is_the_answer(self) -> None:
        scope = _scope((b"accept", b"first"), (b"accept", b"second"))

        assert request_header(scope, "Accept") == "first"

    def test_an_absent_header_is_none(self) -> None:
        assert request_header(_scope(), "Authorization") is None


class TestResponseHeader:
    def test_it_is_added_when_absent(self) -> None:
        message: Message = {"type": "http.response.start", "status": 200}

        set_response_header(message, "X-Request-ID", "abc")

        assert message["headers"] == [(b"x-request-id", b"abc")]

    def test_it_replaces_every_value_of_the_same_name(self) -> None:
        message: Message = {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"X-Request-ID", b"one"), (b"vary", b"x"), (b"x-request-id", b"two")],
        }

        set_response_header(message, "X-Request-ID", "abc")

        assert message["headers"] == [(b"vary", b"x"), (b"x-request-id", b"abc")]


class TestRequestState:
    def test_it_is_created_once_and_shared(self) -> None:
        scope = _scope()

        request_state(scope)["request_id"] = "r-1"

        assert scope["state"] == {"request_id": "r-1"}
        assert request_state(scope) is scope["state"]


class TestSendJson:
    @staticmethod
    def _app(content: object, headers: dict[str, str] | None = None) -> ASGIApp:
        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            await send_json(send, status=418, content=content, headers=headers)

        return app

    def test_the_body_is_compact_json_with_its_length_declared(self) -> None:
        response = AsgiClient(self._app({"error": {"code": "X", "details": {}}})).get("/")

        assert response.status_code == 418
        assert response.content == b'{"error":{"code":"X","details":{}}}'
        assert response.headers["content-type"] == "application/json"
        assert response.headers["content-length"] == str(len(response.content))

    def test_text_outside_ascii_goes_out_as_utf_8_not_escaped(self) -> None:
        response = AsgiClient(self._app({"message": "файл слишком большой"})).get("/")

        assert "файл".encode() in response.content
        assert json.loads(response.content) == {"message": "файл слишком большой"}

    def test_the_caller_s_headers_are_sent(self) -> None:
        response = AsgiClient(self._app({}, {"Retry-After": "7"})).get("/")

        assert response.headers["retry-after"] == "7"

    def test_a_number_json_cannot_carry_is_refused(self) -> None:
        with pytest.raises(ValueError, match="JSON compliant"):
            AsgiClient(self._app({"value": float("nan")})).get("/")


class TestMiddleware:
    def test_it_holds_the_class_and_its_arguments_apart_from_the_application(self) -> None:
        middleware = Middleware(JsonRoutes, 1, flag=True)

        assert middleware.cls is JsonRoutes
        assert middleware.args == (1,)
        assert middleware.kwargs == {"flag": True}

    def test_it_reads_as_what_was_written(self) -> None:
        assert repr(Middleware(JsonRoutes, 1, flag=True)) == "Middleware(JsonRoutes, 1, flag=True)"


class TestJsonRoutes:
    def test_an_unrouted_request_is_a_bare_404(self) -> None:
        response = AsgiClient(JsonRoutes()).get("/nowhere")

        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}

    def test_a_handler_may_be_a_coroutine(self) -> None:
        routes = JsonRoutes()

        @routes.post("/echo")
        async def echo(scope: Scope, body: bytes) -> dict[str, int]:
            return {"received": len(body)}

        assert AsgiClient(routes).post("/echo", content=b"abc").json() == {"received": 3}


class TestAsgiClient:
    def test_its_own_headers_go_with_every_request_and_a_call_s_win(self) -> None:
        routes = JsonRoutes()

        @routes.get("/who")
        def who(scope: Scope, body: bytes) -> dict[str, str | None]:
            return {"id": request_header(scope, "X-Request-ID")}

        client = AsgiClient(routes, headers={"X-Request-ID": "default"})

        assert client.get("/who").json() == {"id": "default"}
        assert client.get("/who", headers={"X-Request-ID": "mine"}).json() == {"id": "mine"}

    def test_an_unanswered_exception_becomes_a_500_when_asked_to(self) -> None:
        routes = JsonRoutes()

        @routes.get("/boom")
        def boom(scope: Scope, body: bytes) -> object:
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            AsgiClient(routes).get("/boom")
        assert AsgiClient(routes, raise_app_exceptions=False).get("/boom").status_code == 500
