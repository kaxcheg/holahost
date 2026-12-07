"""This service's half of the exception -> envelope mapping, as the Django stack serves it.
Its peer is `tests/unit/interface/fastapi/test_errors.py`.

The machinery is `holahost_django.error_handlers`' and is tested there: which of DRF's and
Django's own exceptions is which answer, the closed vocabulary, the log level following the
status. What is left here is what this service decides — which errors it publishes and with
what status, and that its own untranslated domain-invariant violation is answered `500` by
the handler rather than left to Django, which would log a traceback of its own.

The table itself is no stack's: `tests/unit/interface/http/test_errors.py` holds it to the
same statuses with no framework in sight.

Nothing of Django is imported at the top of this module: `build_views_app` sets it up first.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from holahost_auth import TokenContext
from holahost_http import InvalidPayloadError, NotFoundError
from holahost_http.testing import AsgiClient
from tests._support.django import build_views_app

from config.logging import configure_logging
from interface.http.errors import ERROR_CONTRACT

_ROUTES = "tests.unit.interface.django.error_routes"
_TOKEN = TokenContext(subject="user-123", client_id="cli-1", roles=(), act=None)
_HEADERS = {"X-Request-ID": "test-request-id"}
_INTERNAL_INVARIANT_MESSAGE = "Total must not be negative (got total=-3)"


@pytest.fixture
def client() -> Iterator[AsgiClient]:
    """The service's own Django settings — its error contract among them — serving routes
    that raise instead of the service's."""
    app = build_views_app(_TOKEN)
    # After `build_views_app`: Django's test tooling reads its settings as it loads.
    from django.test.utils import override_settings

    with override_settings(ROOT_URLCONF=_ROUTES):
        yield AsgiClient(app, raise_app_exceptions=False)


class TestTheContract:
    def test_every_published_error_answers_its_declared_status(self, client: AsgiClient) -> None:
        """The table decides, so a changed number shows up as a changed test rather than a
        changed handler."""
        for path, error in [
            ("/invalid-payload", InvalidPayloadError),
            ("/not-found", NotFoundError),
        ]:
            response = client.get(path, headers=_HEADERS)
            assert response.status_code == ERROR_CONTRACT[error], path
            assert response.json()["error"]["code"] == error.__name__, path


class TestDomainValidationErrorIsInternal:
    """The `SILENT_500_TYPES` wiring. Both halves are a defect: an unset `field` is internal by
    definition, and a `field`-carrying one that got this far means the use case owing it a
    published error did not produce one."""

    def test_an_invariant_violation_is_500_without_leaking(self, client: AsgiClient) -> None:
        response = client.get("/domain-invariant", headers=_HEADERS)

        assert response.status_code == 500
        assert response.json()["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }
        assert "total=" not in response.text

    def test_the_reason_reaches_the_log(
        self, client: AsgiClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The body carries nothing, so this line is the only place the cause survives.
        configure_logging()

        client.get("/domain-invariant", headers=_HEADERS)

        assert _INTERNAL_INVARIANT_MESSAGE in capsys.readouterr().out

    def test_django_logs_no_traceback_of_its_own(
        self, client: AsgiClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        # What pins the registration: a type missing from `SILENT_500_TYPES` is re-raised by
        # the handler, and Django then reports the exception itself, on this logger, with
        # its message and traceback — outside the completion event and its allowlist.
        configure_logging()

        with caplog.at_level(logging.ERROR, logger="django.request"):
            client.get("/domain-invariant", headers=_HEADERS)

        reported = [
            record
            for record in caplog.records
            if record.name == "django.request" and record.exc_info
        ]
        assert reported == []

    def test_an_untranslated_field_error_is_also_500_not_a_guessed_4xx(
        self, client: AsgiClient
    ) -> None:
        response = client.get("/untranslated-field-error", headers=_HEADERS)

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}
