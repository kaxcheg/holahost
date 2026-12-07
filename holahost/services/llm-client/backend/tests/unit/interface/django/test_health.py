"""Unit tests for GET <API_BASE_URL>/health, as the Django stack serves it."""

from __future__ import annotations

import json

import pytest
from holahost_http.testing import AsgiClient
from tests._support.django import build_views_app

from config.logging import configure_logging
from interface.http.api_base import API_BASE_URL

# Under the service's own base path, where `holahost_django.urls` mounts every route — so
# these tests exercise the real, gateway-reachable URL rather than a bare `/health` no
# deployment ever serves.
_HEALTH_URL = f"{API_BASE_URL}/health"
_VIEWS = "interface.django.health"


@pytest.fixture
def client() -> AsgiClient:
    # No caller injected: health is the one view that needs none.
    return AsgiClient(build_views_app(None), raise_app_exceptions=False)


def _unreachable() -> None:
    raise ConnectionError("db down")


class TestHealth:
    def test_ok_when_the_dependencies_are_ready(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(f"{_VIEWS}.ping_database", lambda: None)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_no_auth_header_required(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(f"{_VIEWS}.ping_database", lambda: None)

        response = client.get(_HEALTH_URL)  # no Authorization header, no caller in scope

        assert response.status_code == 200

    def test_503_when_a_dependency_is_unavailable(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(f"{_VIEWS}.ping_database", _unreachable)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}

    def test_the_reason_reaches_the_log(
        self,
        client: AsgiClient,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # The body says nothing on purpose, so the log is the only place an operator finds why.
        configure_logging()
        monkeypatch.setattr(f"{_VIEWS}.ping_database", _unreachable)

        client.get(_HEALTH_URL)

        event = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert event["event"] == "health_unavailable"
        assert event["level"] == "WARNING"
        assert "db down" in event["error_reason"]
