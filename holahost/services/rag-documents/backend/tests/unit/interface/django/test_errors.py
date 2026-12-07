"""This service's half of the exception -> envelope mapping, as the Django stack serves it.
Its peer is `tests/unit/interface/fastapi/test_errors.py`, and the cases are the same.

The machinery is `holahost_django.error_handlers`' and is tested there: which of DRF's and
Django's own exceptions is which answer, the closed vocabulary, the log level following the
status. What is left here is what this service decides — which errors it publishes and with
what status, and that its own untranslated domain-invariant violation is answered `500` by
the handler rather than left to Django, which would log a traceback of its own.

The table itself is no stack's: `tests/unit/interface/http/test_errors.py` holds it to the
same statuses with no framework in sight, and the integration suite holds both stacks to
the same answers.

Nothing of Django is imported at the top of this module: `build_views_app` sets it up first.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from holahost_auth import TokenContext
from holahost_http import NotFoundError
from holahost_http.testing import AsgiClient
from tests._support.django import build_views_app

from application.exceptions import (
    TooManyChunksError,
    UnsupportedMediaTypeError,
    UploadTooLargeError,
)
from config.logging import configure_logging
from interface.http.errors import ERROR_CONTRACT

_ROUTES = "tests.unit.interface.django.error_routes"
_TOKEN = TokenContext(subject="user-123", client_id="cli-1", roles=(), act=None)
_HEADERS = {"X-Request-ID": "test-request-id"}
_INTERNAL_INVARIANT_MESSAGE = "Embedding must be L2-normalized (got norm=0.9993)"


@pytest.fixture
def client() -> Iterator[AsgiClient]:
    """The service's own Django settings — its error contract among them — serving routes
    that raise instead of the service's."""
    app = build_views_app(_TOKEN)
    # After `build_views_app`: Django's test tooling reads its settings as it loads.
    from django.test.utils import override_settings

    with override_settings(ROOT_URLCONF=_ROUTES):
        yield AsgiClient(app, raise_app_exceptions=False, headers=_HEADERS)


class TestTheContract:
    def test_every_published_error_answers_its_declared_status(self, client: AsgiClient) -> None:
        """One assertion per row of `ERROR_CONTRACT` that a route here can raise —
        the point being that the table is what decides, so a changed number shows up
        as a changed test rather than a changed handler."""
        for path, error in [
            ("/upload-too-large", UploadTooLargeError),
            ("/unsupported-media-type", UnsupportedMediaTypeError),
            ("/too-many-chunks", TooManyChunksError),
            ("/not-found", NotFoundError),
        ]:
            response = client.get(path)
            assert response.status_code == ERROR_CONTRACT[error], path
            assert response.json()["error"]["code"] == error.__name__, path

    def test_two_errors_may_share_a_status_and_stay_distinguishable(
        self, client: AsgiClient
    ) -> None:
        # `TooManyChunksError` and `ParsedTextTooLargeError` are both 422; the identity,
        # not the status, is what a consumer branches on.
        assert client.get("/too-many-chunks").status_code == 422
        assert client.get("/too-many-chunks").json()["error"]["code"] == "TooManyChunksError"

    def test_details_reach_the_caller(self, client: AsgiClient) -> None:
        response = client.get("/upload-too-large")

        assert response.json()["error"]["details"] == {"limit": 100, "actual": 200}

    def test_an_error_this_service_never_published_is_internal(self, client: AsgiClient) -> None:
        # A 500 body carries no internal detail; the reason goes to the log.
        response = client.get("/unmapped")

        assert response.status_code == 500
        assert response.json()["error"] == {
            "code": "InternalError",
            "message": "internal error",
            "details": {},
        }
        assert "norm=" not in response.text


class TestDomainValidationErrorIsInternal:
    """This service's `SILENT_500_TYPES` wiring. Both halves are a defect: an unset
    `field` is internal by definition, and a `field`-carrying one that got this far means
    the use case owing it a published error did not produce one."""

    def test_an_invariant_violation_maps_to_500_without_leaking(self, client: AsgiClient) -> None:
        response = client.get("/domain-invariant")

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}
        assert "norm=" not in response.text

    def test_the_reason_reaches_the_log(
        self, client: AsgiClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The body carries nothing, so this line is the only place the cause survives.
        configure_logging()

        client.get("/domain-invariant")

        assert _INTERNAL_INVARIANT_MESSAGE in capsys.readouterr().out

    def test_django_logs_no_traceback_of_its_own(
        self, client: AsgiClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        # What pins the registration: a type missing from `SILENT_500_TYPES` is re-raised by
        # the handler, and Django then reports the exception itself, on this logger, with
        # its message and traceback — outside the completion event and its allowlist.
        configure_logging()

        with caplog.at_level(logging.ERROR, logger="django.request"):
            client.get("/domain-invariant")

        reported = [
            record
            for record in caplog.records
            if record.name == "django.request" and record.exc_info
        ]
        assert reported == []

    def test_an_untranslated_field_error_is_also_500_not_a_guessed_4xx(
        self, client: AsgiClient
    ) -> None:
        response = client.get("/untranslated-field-error")

        assert response.status_code == 500
        assert response.json()["error"]["details"] == {}
        assert "name" not in response.json()["error"]["message"]

    def test_an_untranslated_subclass_is_covered_by_the_same_registration(
        self, client: AsgiClient
    ) -> None:
        # `ChunkCountExceededError` is a `DomainValidationError`; the lookup walks the MRO,
        # so listing the base covers it — which is what makes "the use case that forgot to
        # translate it" a 500 rather than an unhandled crash.
        response = client.get("/untranslated-chunk-count")

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"
