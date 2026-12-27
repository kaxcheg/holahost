"""Tests for the `IndexingQueue` adapter, without a broker.

What only a broker shows — that a confirmed task is held, that a stopped one refuses in
time, that a queue that is not there does not swallow a task — is pinned against a real
RabbitMQ in `tests/integration/infrastructure/queue/`.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from kombu.exceptions import OperationalError

from application.exceptions import IndexingUnavailableError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.queue.celery_app import (
    ACCEPTED_AT_HEADER,
    INDEXING_PUBLISH_TIMEOUT_SECONDS,
    QUEUE_NAME,
    REQUEST_ID_HEADER,
    TASK_NAME,
    build_celery_app,
)
from infrastructure.queue.indexing_queue import CeleryIndexingQueue

_NOWHERE = "amqp://guest:guest@127.0.0.1:1//"


class TestAPublish:
    def test_carries_the_three_values_and_the_request_id_as_a_header(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = build_celery_app(_NOWHERE)
        sent: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(app, "send_task", lambda name, **options: sent.append((name, options)))
        document_id = DocumentId.new()

        CeleryIndexingQueue(app, request_id="req-1").enqueue(
            document_id, 3, OwnerSubject("user-123")
        )

        ((name, options),) = sent
        options["headers"].pop(ACCEPTED_AT_HEADER)
        assert name == TASK_NAME
        assert options["kwargs"] == {
            "document_id": str(document_id),
            "version": 3,
            "owner": "user-123",
        }
        assert options["queue"] == QUEUE_NAME
        assert options["headers"] == {REQUEST_ID_HEADER: "req-1"}

    def test_carries_when_the_upload_was_accepted_as_a_header(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The start of the upload's time to be searchable, which the run's line ends: wall
        # clock, in milliseconds since the epoch — the two ends are read in two processes.
        app = build_celery_app(_NOWHERE)
        sent: list[dict[str, Any]] = []
        monkeypatch.setattr(app, "send_task", lambda name, **options: sent.append(options))

        before = time.time() * 1000
        CeleryIndexingQueue(app, request_id=None).enqueue(
            DocumentId.new(), 1, OwnerSubject("user-123")
        )
        after = time.time() * 1000

        (options,) = sent
        accepted_at = options["headers"][ACCEPTED_AT_HEADER]
        assert isinstance(accepted_at, int)
        assert before - 1 <= accepted_at <= after

    def test_is_bounded_and_tried_once_more_at_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # It runs while the request holds the document's lock: Celery's default retry policy
        # — three more attempts, with pauses — would stretch that. One more, with no pause,
        # is for a pooled connection the broker closed meanwhile.
        app = build_celery_app(_NOWHERE)
        sent: list[dict[str, Any]] = []
        monkeypatch.setattr(app, "send_task", lambda name, **options: sent.append(options))

        CeleryIndexingQueue(app, request_id=None).enqueue(
            DocumentId.new(), 1, OwnerSubject("user-123")
        )

        (options,) = sent
        assert options["retry"] is True
        assert options["retry_policy"] == {
            "max_retries": 1,
            "interval_start": 0,
            "interval_step": 0,
            "interval_max": 0,
        }
        assert options["timeout"] == INDEXING_PUBLISH_TIMEOUT_SECONDS
        assert options["confirm_timeout"] == INDEXING_PUBLISH_TIMEOUT_SECONDS
        # Unroutable is a refusal, not a confirmed publish into nothing.
        assert options["mandatory"] is True


class TestABrokerThatDoesNotTakeTheTask:
    def test_a_library_failure_is_the_port_s_refusal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = build_celery_app(_NOWHERE)

        def _refuse(name: str, **options: object) -> None:
            raise OperationalError("connection refused")

        monkeypatch.setattr(app, "send_task", _refuse)

        with pytest.raises(IndexingUnavailableError):
            CeleryIndexingQueue(app, request_id=None).enqueue(
                DocumentId.new(), 1, OwnerSubject("user-123")
            )

    def test_an_unreachable_one_refuses_within_the_timeout(self) -> None:
        queue = CeleryIndexingQueue(build_celery_app(_NOWHERE), request_id=None)
        started = time.monotonic()

        with pytest.raises(IndexingUnavailableError):
            queue.enqueue(DocumentId.new(), 1, OwnerSubject("user-123"))

        assert time.monotonic() - started < INDEXING_PUBLISH_TIMEOUT_SECONDS + 1
