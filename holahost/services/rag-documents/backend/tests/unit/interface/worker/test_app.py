"""Tests for the worker's shared half: the Celery application a stack's worker entry point
builds, with no broker and no database.

A real worker — the image's command, against a real RabbitMQ — is in
`tests/integration/scripts/`.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from typing import Any

import pytest
from celery.signals import task_failure, task_rejected, task_unknown, worker_process_init
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeOwnerScope,
    FakeUnitOfWork,
)

from config.logging import configure_logging
from infrastructure.queue.celery_app import ACCEPTED_AT_HEADER, QUEUE_NAME, TASK_NAME
from interface.worker import app as worker
from interface.worker.index_document import RETRIED_FAILURES, RunStorage

_BROKER = "amqp://guest:guest@127.0.0.1:1//"
_KWARGS = {"document_id": "d-1", "version": 2, "owner": "user-123"}
# `x-death` entries as RabbitMQ writes them: one rejected from the indexing queue into the
# dead-letter queue, one expired out of a queue of Celery's delayed delivery.
_DEAD_LETTERED = {"queue": QUEUE_NAME, "reason": "rejected", "count": 1, "exchange": ""}
_DELAYED = {"queue": "celery_delayed_0", "reason": "expired", "count": 1, "exchange": ""}


def _storage() -> RunStorage:
    uow = FakeUnitOfWork()
    return RunStorage(uow, FakeOwnerScope(), FakeDocumentsRepo(), FakeDocumentSources())


def _build(prepare_child: Callable[[], None] = lambda: None) -> Any:
    return worker.build_worker_app(_BROKER, prepare_child=prepare_child, storage=_storage)


def _calls_of_the_task(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What the task hands the task function, with nothing behind it run."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(worker, "index_document", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(worker, "get_parser", lambda: "parser")
    monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
    monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")
    return calls


@pytest.fixture(autouse=True)
def _disconnect_receivers() -> Any:
    signals = (worker_process_init, task_failure, task_unknown, task_rejected)
    receivers = [list(signal.receivers) for signal in signals]
    yield
    for signal, kept in zip(signals, receivers, strict=True):
        signal.receivers[:] = kept


class TestTheWorkerApp:
    def test_runs_the_indexing_task_under_its_wire_name_from_its_queue(self) -> None:
        app = _build()

        assert TASK_NAME in app.tasks
        assert app.conf.task_default_queue == QUEUE_NAME
        assert [queue.name for queue in app.conf.task_queues] == [QUEUE_NAME]

    def test_a_failed_or_cut_run_is_not_acknowledged_by_settings_that_outlive_celery_6(
        self,
    ) -> None:
        # Acknowledged after the run, and not when it failed past the task function's guard
        # (rejected into the dead-letter queue) or was cut by the hard limit (delivered
        # again). Said through the two settings that replace
        # `task_acks_on_failure_or_timeout`, deprecated by Celery 6 and removed by 7: a
        # release without it would leave both to their defaults, which acknowledge — a
        # failed task dropped instead of dead-lettered.
        app = _build()
        task = app.tasks[TASK_NAME]

        assert (task.acks_late, task.reject_on_worker_lost) == (True, True)
        assert (task.acks_on_failure, task.acks_on_timeout) == (False, False)
        assert (app.conf.task_acks_on_failure, app.conf.task_acks_on_timeout) == (False, False)
        assert "task_acks_on_failure_or_timeout" not in app.conf.changes

    def test_the_task_reads_the_request_id_its_message_carries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []
        monkeypatch.setattr(worker, "index_document", lambda **kwargs: calls.append(kwargs))
        monkeypatch.setattr(worker, "get_parser", lambda: "parser")
        monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
        monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")
        app = _build()

        app.tasks[TASK_NAME].apply(
            kwargs={"document_id": "d-1", "version": 2, "owner": "user-123"},
            headers={"request_id": "req-9"},
        )

        ((call),) = calls
        assert (call["document_id"], call["version"], call["owner"]) == ("d-1", 2, "user-123")
        assert call["request_id"] == "req-9"
        assert isinstance(call["storage"], RunStorage)

    def test_the_task_reads_when_its_upload_was_accepted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _calls_of_the_task(monkeypatch)

        _build().tasks[TASK_NAME].apply(
            kwargs=_KWARGS, headers={ACCEPTED_AT_HEADER: 1_700_000_000_500}
        )

        ((call),) = calls
        assert call["accepted_at"] == 1_700_000_000.5

    @pytest.mark.parametrize("value", [None, "1700000000500", True])
    def test_a_message_without_a_readable_acceptance_time_has_none(
        self, value: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A task queued before the header existed, or by hand: it runs, its line has no time.
        calls = _calls_of_the_task(monkeypatch)
        headers = {} if value is None else {ACCEPTED_AT_HEADER: value}

        _build().tasks[TASK_NAME].apply(kwargs=_KWARGS, headers=headers)

        ((call),) = calls
        assert call["accepted_at"] is None

    def test_a_task_moved_back_from_the_dead_letter_queue_is_redriven(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # RabbitMQ records each dead-lettering in `x-death`, and a shovel moving the message
        # back keeps it: the queue it was rejected from is the indexing queue.
        calls = _calls_of_the_task(monkeypatch)

        _build().tasks[TASK_NAME].apply(kwargs=_KWARGS, headers={"x-death": [_DEAD_LETTERED]})

        ((call),) = calls
        assert call["redriven"] is True

    @pytest.mark.parametrize(
        "headers",
        [{}, {"x-death": [_DELAYED]}, {"x-death": "not a list"}],
        ids=["first delivery", "after a retry's pause", "unreadable"],
    )
    def test_any_other_task_is_not_redriven(
        self, headers: dict[str, object], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A retry's pause is spent in Celery's delayed-delivery queues, which RabbitMQ also
        # records in `x-death` — as an expiry from a queue of their own.
        calls = _calls_of_the_task(monkeypatch)

        _build().tasks[TASK_NAME].apply(kwargs=_KWARGS, headers=headers)

        ((call),) = calls
        assert call["redriven"] is False


class TestATaskTheWorkerCannotRun:
    """What leaves the task as an exception — anything but a database that is away — is
    rejected without requeueing, and RabbitMQ moves it to the dead-letter queue. The
    worker says so in a line of its own, since Celery's is not let through."""

    def test_is_told_in_a_line_with_what_the_message_named(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def _outside_the_guard(**_: Any) -> None:
            raise RuntimeError("storage could not be composed")

        monkeypatch.setattr(worker, "index_document", _outside_the_guard)
        monkeypatch.setattr(worker, "get_parser", lambda: "parser")
        monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
        monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")
        configure_logging()
        app = _build()

        result = app.tasks[TASK_NAME].apply(
            kwargs={"document_id": "d-1", "version": 2, "owner": "user-123"},
            headers={"request_id": "req-9"},
        )

        assert result.failed()
        lines = [json.loads(raw) for raw in capsys.readouterr().out.splitlines() if raw]
        (line,) = [line for line in lines if line.get("event") == "task_dead_lettered"]
        assert (line["level"], line["route"], line["outcome"]) == (
            "ERROR",
            "TASK index_document",
            "RuntimeError",
        )
        assert (line["request_id"], line["sub"], line["document_id"], line["version"]) == (
            "req-9",
            "user-123",
            "d-1",
            2,
        )
        assert "storage could not be composed" in line["error_reason"]
        assert line["redriven"] is False

    def test_a_redriven_task_dead_lettered_again_is_told_so(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Its upload was counted when it was dead-lettered the first time.
        def _outside_the_guard(**_: Any) -> None:
            raise RuntimeError("storage could not be composed")

        monkeypatch.setattr(worker, "index_document", _outside_the_guard)
        monkeypatch.setattr(worker, "get_parser", lambda: "parser")
        monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
        monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")
        configure_logging()

        _build().tasks[TASK_NAME].apply(kwargs=_KWARGS, headers={"x-death": [_DEAD_LETTERED]})

        lines = [json.loads(raw) for raw in capsys.readouterr().out.splitlines() if raw]
        (line,) = [line for line in lines if line.get("event") == "task_dead_lettered"]
        assert line["redriven"] is True

    def test_the_dead_letter_queue_is_declared_by_the_worker(self) -> None:
        # Nothing else declares it: Celery declares the queues a worker reads, and the
        # application the one it publishes to.
        assert worker.DeclareDeadLetterQueue in _build().steps["consumer"]


class TestADatabaseThatIsAway:
    """What `index_document` lets escape is retried by Celery: the task whole, after a
    pause that doubles up to a minute, for as long as the database is away."""

    def test_is_retried_with_a_growing_pause_and_no_count_limit(self) -> None:
        task = _build().tasks[TASK_NAME]

        assert tuple(task.autoretry_for) == RETRIED_FAILURES
        assert (task.retry_backoff, task.retry_backoff_max, task.retry_jitter) == (True, 60, True)
        assert task.max_retries is None

    @pytest.mark.parametrize("away", RETRIED_FAILURES)
    def test_the_retried_task_runs_again_with_the_same_message(
        self, away: type[Exception], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def _away_once(**kwargs: Any) -> None:
            calls.append(kwargs)
            if len(calls) == 1:
                raise away

        monkeypatch.setattr(worker, "index_document", _away_once)
        monkeypatch.setattr(worker, "get_parser", lambda: "parser")
        monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
        monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")

        # Run eagerly, a retry runs at once and in place: what is checked is that it runs,
        # with the same values. Its pause, and the request id it carries in its header,
        # are a real worker's (`tests/integration/scripts/test_worker_command.py`).
        result = (
            _build()
            .tasks[TASK_NAME]
            .apply(kwargs={"document_id": "d-1", "version": 2, "owner": "user-123"})
        )

        assert result.successful()
        assert [(c["document_id"], c["version"], c["owner"]) for c in calls] == [
            ("d-1", 2, "user-123")
        ] * 2


class TestAChildProcess:
    """The parent holds configuration only; each pool child builds what a run needs when it
    starts, and runs no task before it has."""

    @pytest.fixture(autouse=True)
    def _cheap_singletons(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(worker, "get_parser", lambda: "parser")
        monkeypatch.setattr(worker, "get_chunker", lambda: "chunker")
        monkeypatch.setattr(worker, "get_embedding_model", lambda: "embedder")

    def test_that_cannot_build_its_chunker_exits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Built in a run, it would raise past the task function's guard, and Celery drops a
        # task that raises: its upload would stay `pending` for ever. Built when the child
        # starts, it fails the child instead, and the task waits in the queue.
        exits: list[int] = []
        monkeypatch.setattr(os, "_exit", exits.append)

        def broken() -> None:
            raise ValueError("CHUNK_WINDOW_TOKENS exceeds the model's input")

        monkeypatch.setattr(worker, "get_chunker", broken)
        _build()
        worker_process_init.send(sender=None)

        assert exits == [1]

    def test_builds_what_a_run_needs_when_it_starts(self) -> None:
        built: list[str] = []
        _build(prepare_child=lambda: built.append("built"))

        worker_process_init.send(sender=None)

        assert built == ["built"]

    def test_that_cannot_build_it_exits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Celery swallows what a receiver of this signal raises, and the child would go on
        # to take tasks it cannot run — each burning an attempt. It has to leave itself.
        exits: list[int] = []
        monkeypatch.setattr(os, "_exit", exits.append)

        def broken() -> None:
            raise RuntimeError("refusing to start: role can bypass RLS")

        _build(prepare_child=broken)
        worker_process_init.send(sender=None)

        assert exits == [1]


class TestCeleryOwnLoggers:
    def test_are_quietened(self) -> None:
        _build()

        assert logging.getLogger("celery").level == logging.WARNING
        assert logging.getLogger("kombu").level == logging.WARNING
