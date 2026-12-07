"""Unit tests for GET /api/rag-documents/health, as the Django stack serves it."""

from __future__ import annotations

import pytest
from holahost_http.testing import AsgiClient
from tests._support.django import build_views_app

# Under the service's own base path, where `holahost_django.urls` mounts every route — so
# these tests exercise the real, gateway-reachable URL rather than a bare `/health` no
# deployment ever serves.
_HEALTH_URL = "/api/rag-documents/health"
_HEALTH = "interface.django.health"
_DEPENDENCIES = "interface.django.dependencies"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> AsgiClient:
    # No caller injected: health is the one view that needs none.
    test_client = AsgiClient(build_views_app(None), raise_app_exceptions=False)
    monkeypatch.setattr(f"{_DEPENDENCIES}.get_embedding_model", lambda: object())
    return test_client


class TestHealth:
    def test_ok_when_db_and_model_are_ready(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(f"{_HEALTH}.ping_database", lambda: None)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_no_auth_header_and_no_request_id_required(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(f"{_HEALTH}.ping_database", lambda: None)

        response = client.get(_HEALTH_URL)  # no Authorization header, no caller in scope

        assert response.status_code == 200

    def test_503_when_db_unavailable(
        self, client: AsgiClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unreachable() -> None:
            raise ConnectionError("db down")

        monkeypatch.setattr(f"{_HEALTH}.ping_database", unreachable)

        response = client.get(_HEALTH_URL)

        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}
