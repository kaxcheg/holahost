"""Django behind the edge: what a request meets before Django sees it.

The middleware and their order are tested where they live, in `holahost-http`. What this
asserts is that a Django application built by `create_edge_app` is actually behind them,
and that the routes are where the gateway will look.
"""

from __future__ import annotations

import asyncio

import pytest
from holahost_http import (
    InvalidPayloadError,
    MalformedRequestError,
    Message,
    Middleware,
    NotFoundError,
)

from holahost_django import create_edge_app, service_settings
from tests.support import HEADERS, StubAuth, build_app, client


class TestTheEdgeIsInFront:
    def test_health_needs_neither_a_token_nor_a_request_id(self) -> None:
        response = client().get("/api/svc/health")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_a_guarded_route_requires_the_request_id(self) -> None:
        # Refused by the edge, mute, before Django runs — a valid caller changes nothing.
        response = client().get("/api/svc/whoami", headers={"X-Test-Caller": "user-1"})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "MalformedRequestError"
        assert response.json()["error"]["details"] == {}

    def test_an_oversized_body_is_refused_before_django_reads_it(self) -> None:
        response = client().post("/api/svc/validated", content=b"x" * 2048, headers=HEADERS)

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "PayloadTooLargeError"

    def test_the_request_id_is_echoed_on_what_django_answers(self) -> None:
        response = client().get("/api/svc/whoami", headers=HEADERS)

        assert response.headers["X-Request-ID"] == "req-1"


class TestWhatCannotBeForgotten:
    def test_every_route_is_mounted_under_the_base_path(self) -> None:
        # The service's URL module says `health`; the platform's root configuration is
        # what puts it where the gateway and the deploy's smoke check look for it.
        assert client().get("/health", headers=HEADERS).status_code == 404
        assert client().get("/api/svc/health", headers=HEADERS).status_code == 200

    def test_the_base_path_is_mounted_to_the_letter(self) -> None:
        # Django's `path()` would read `<svc>` as "capture a segment" — and then any path of
        # that shape would reach the service's views, each handed an argument it does not
        # take. Imported here: the module reads Django's settings as it loads.
        client()
        import re

        from holahost_django.urls import base_path_route

        route = re.compile(base_path_route("/api/<svc>"))

        assert route.match("api/<svc>/health")
        assert not route.match("api/anything/health")
        assert not route.match("api/<svc>")

    def test_a_contract_without_invalid_payload_stops_the_settings_being_built(self) -> None:
        with pytest.raises(RuntimeError, match="InvalidPayloadError"):
            service_settings(
                installed_apps=[],
                database={},
                api_base_url="/api/svc",
                urlconf="tests.urls",
                error_contract={NotFoundError: 404},
            )

    def test_authentication_built_without_public_paths_is_refused(self) -> None:
        with pytest.raises(TypeError, match="public_paths"):
            create_edge_app(
                authentication=Middleware(StubAuth),
                rate_limiter=object(),  # type: ignore[arg-type]
                bucket_for=lambda method, path: None,
                max_request_body_size=1024,
                missing_request_id_error=MalformedRequestError(),
            )


class TestLifespan:
    def test_the_server_s_lifespan_protocol_is_acknowledged(self) -> None:
        # What a server says to an application on start and on stop. Django's own handler
        # raises on it; here it is answered — through the whole edge, which has to let a
        # scope that is not a request pass.
        app = build_app()
        inbox: list[Message] = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
        answered: list[str] = []

        async def receive() -> Message:
            return inbox.pop(0)

        async def send(message: Message) -> None:
            answered.append(message["type"])

        async def serve() -> None:
            await app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)

        asyncio.run(serve())

        assert answered == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
        assert client().get("/api/svc/health").status_code == 200


def test_the_published_contract_names_invalid_payload() -> None:
    # Guards the test application itself: the validation tests answer with this error.
    from tests.support import CONTRACT

    assert InvalidPayloadError in CONTRACT
