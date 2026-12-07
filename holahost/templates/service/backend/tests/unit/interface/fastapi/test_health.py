"""Unit tests for GET <API_BASE_URL>/health."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.logging import configure_logging
from interface.fastapi.dependencies import get_engine
from interface.fastapi.health import router as health_router
from interface.http.api_base import API_BASE_URL

# Mounted the same way `create_app()` mounts it, under the service's own base path — so
# these tests exercise the real, gateway-reachable URL rather than a bare `/health` no
# deployment ever serves.
_HEALTH_URL = f"{API_BASE_URL}/health"


def _build_app() -> FastAPI:
    app = FastAPI()
    app.include_router(health_router, prefix=API_BASE_URL)
    return app


class _FakeConnection:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _WorkingEngine:
    def connect(self) -> contextlib.AbstractContextManager[_FakeConnection]:
        @contextlib.contextmanager
        def _cm() -> Iterator[_FakeConnection]:
            yield _FakeConnection()

        return _cm()


class _BrokenEngine:
    def connect(self) -> contextlib.AbstractContextManager[_FakeConnection]:
        raise ConnectionError("db down")


class TestHealth:
    def test_ok_when_the_dependencies_are_ready(self) -> None:
        app = _build_app()
        app.dependency_overrides[get_engine] = lambda: _WorkingEngine()
        client = TestClient(app)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_no_auth_header_required(self) -> None:
        app = _build_app()
        app.dependency_overrides[get_engine] = lambda: _WorkingEngine()
        client = TestClient(app)

        response = client.get(_HEALTH_URL)  # no Authorization header at all

        assert response.status_code == 200

    def test_503_when_a_dependency_is_unavailable(self) -> None:
        app = _build_app()
        app.dependency_overrides[get_engine] = lambda: _BrokenEngine()
        client = TestClient(app)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}

    def test_the_reason_reaches_the_log(self, capsys: pytest.CaptureFixture[str]) -> None:
        # The body says nothing on purpose, so the log is the only place an operator finds why.
        configure_logging()
        app = _build_app()
        app.dependency_overrides[get_engine] = lambda: _BrokenEngine()

        TestClient(app).get(_HEALTH_URL)

        event = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert event["event"] == "health_unavailable"
        assert event["level"] == "WARNING"
        assert "db down" in event["error_reason"]
