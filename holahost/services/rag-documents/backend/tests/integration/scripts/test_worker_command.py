"""The worker's command, run as its container runs it — against a real RabbitMQ.

What no in-process test can show: that `scripts.worker` picks the entry point the image's
`WEB_STACK` names and that its worker indexes a queued upload; that a run killed under the
worker is delivered again and its attempt counted; that a task the database was away for
comes back through the broker after a pause; that queued tasks outlive a restart of the
broker; and that a worker whose pool child cannot build what a run needs runs no task — the
task stays queued rather than burning its attempts.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from holahost_db import DEFAULT_OWNER_SETTING
from sqlalchemy import create_engine, text
from testcontainers.community.rabbitmq import RabbitMqContainer
from tests.integration.conftest import broker_url
from tests.integration.scripts.conftest import (
    BACKEND_ROOT,
    UPLOAD_OWNER,
    accept_upload,
    document_row,
    process_env,
    purge,
    queued_messages,
    stop,
    wait_for,
    worker_process,
)

from infrastructure.db.document_lock import lock_document_statement
from infrastructure.queue.celery_app import (
    DEAD_LETTER_QUEUE_NAME,
    QUEUE_NAME,
    REQUEST_ID_HEADER,
    TASK_NAME,
    build_publisher_app,
)

pytestmark = pytest.mark.integration

_GUIDEBOOK = (
    b"Check-in is at 15:00. Check-out is at 11:00. "
    b"The wifi password is posted on the fridge. "
    b"Parking is available in the garage behind the building. "
    b"For any issues, contact the host through the platform messaging system."
)
# A cold model load downloads the model first; a warm one takes seconds.
_INDEXED_WITHIN = 300.0


def _long_text() -> bytes:
    """A few hundred chunks — under the limit, and seconds of embedding: long enough for a
    run to be killed in the middle of."""
    sentences = (
        f"Room {i} of the guesthouse keeps its own rules about towels, keys and quiet hours."
        for i in range(2500)
    )
    return " ".join(sentences).encode()[:170_000]


@pytest.fixture(autouse=True)
def _empty_queue(broker: RabbitMqContainer) -> None:
    purge(broker)


@pytest.mark.parametrize("stack", ["fastapi", "django"])
def test_the_worker_command_indexes_a_queued_upload(
    stack: str,
    tmp_path: Path,
    pg_dsn: str,
    superuser_dsn: str,
    jwks_url: str,
    broker: RabbitMqContainer,
    django_app: object,
) -> None:
    del django_app  # the suite's Django set up: nothing of it reaches the process
    log = tmp_path / "worker.log"
    document_id = accept_upload(pg_dsn, broker, _GUIDEBOOK)

    with worker_process(process_env(stack, pg_dsn, jwks_url, broker), log):
        row = wait_for(
            lambda: document_row(superuser_dsn, document_id),
            until=lambda row: row is not None and row["status"] != "pending",
            timeout=_INDEXED_WITHIN,
            what="the upload was not indexed",
            log=log,
        )

    assert row["status"] == "indexed", log.read_text()
    assert row["attempts"] == 1
    assert row["chunk_count"] >= 1
    # The run's own line, from the child, in the service's JSON — the request's id with it.
    assert '"route": "TASK index_document"' in log.read_text()
    assert '"request_id": "req-worker"' in log.read_text()


def test_a_run_killed_under_the_worker_resumes_and_its_attempt_counts(
    tmp_path: Path, pg_dsn: str, superuser_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    env = process_env("fastapi", pg_dsn, jwks_url, broker)
    document_id = accept_upload(pg_dsn, broker, _long_text())

    first_log = tmp_path / "first.log"
    with worker_process(env, first_log) as first:
        wait_for(
            lambda: document_row(superuser_dsn, document_id),
            until=lambda row: row is not None and row["attempts"] == 1,
            timeout=_INDEXED_WITHIN,
            what="the run never started",
            log=first_log,
        )
        # The whole worker, by the kernel — as out of memory or a rollout would.
        stop(first, signal.SIGKILL)

    killed = document_row(superuser_dsn, document_id)
    assert killed is not None
    assert (killed["status"], killed["attempts"]) == ("pending", 1), "the run was not cut"

    second_log = tmp_path / "second.log"
    with worker_process(env, second_log):
        row = wait_for(
            lambda: document_row(superuser_dsn, document_id),
            until=lambda row: row is not None and row["status"] != "pending",
            timeout=_INDEXED_WITHIN,
            what="the task was not delivered again",
            log=second_log,
        )

    assert (row["status"], row["attempts"]) == ("indexed", 2), second_log.read_text()


def _completion_lines(log: Path, event: str = "op_completed") -> list[dict[str, Any]]:
    """The worker's lines of one event — the service's JSON, among Celery's own lines."""
    lines = (json.loads(raw) for raw in log.read_text().splitlines() if raw.startswith("{"))
    return [line for line in lines if line.get("event") == event]


def _messages_in(broker: RabbitMqContainer, queue: str) -> int:
    code, output = broker.exec(["rabbitmqctl", "--quiet", "list_queues", "name", "messages"])
    assert code == 0, output
    counts = dict(line.split("\t") for line in output.decode().splitlines() if "\t" in line)
    return int(counts.get(queue, 0))


# The replay `docs/runbook.md` gives: a shovel moving what the dead-letter queue holds now
# back through the queue's exchange, then removing itself.
_REPLAY_SHOVEL = json.dumps(
    {
        "src-protocol": "amqp091",
        "src-uri": "amqp://",
        "src-queue": DEAD_LETTER_QUEUE_NAME,
        "src-predeclared": True,
        "src-delete-after": "queue-length",
        "dest-protocol": "amqp091",
        "dest-uri": "amqp://",
        "dest-exchange": QUEUE_NAME,
        "dest-exchange-key": QUEUE_NAME,
    }
)


def test_a_task_the_worker_cannot_run_is_kept_for_replay(
    tmp_path: Path, pg_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    """A message the task does not take — an argument it does not know, as a release that
    changed it would leave behind — fails before the task's guard and is rejected without
    requeueing. RabbitMQ moves it to the dead-letter queue instead of dropping it, the
    worker's line says so, and the runbook's shovel moves it back once the cause is fixed.
    The worker tells the moved-back task apart: its upload was counted the first time."""
    broker.exec(["rabbitmqctl", "--quiet", "purge_queue", DEAD_LETTER_QUEUE_NAME])
    publisher = build_publisher_app(broker_url(broker))
    try:
        publisher.send_task(
            TASK_NAME,
            kwargs={"document_id": "d-1", "version": 1, "owner": "user-1", "unexpected": 1},
            headers={REQUEST_ID_HEADER: "req-dead"},
        )
    finally:
        publisher.close()

    log = tmp_path / "worker.log"
    with worker_process(process_env("fastapi", pg_dsn, jwks_url, broker), log):
        wait_for(
            lambda: _messages_in(broker, DEAD_LETTER_QUEUE_NAME),
            until=lambda count: count == 1,
            timeout=120,
            what="the task was not dead-lettered",
            log=log,
        )

    # Once, not again and again: rejected without requeueing, the task never came back to
    # the worker.
    (line,) = _completion_lines(log, "task_dead_lettered")
    assert (line["outcome"], line["request_id"], line["document_id"]) == (
        "TypeError",
        "req-dead",
        "d-1",
    )
    assert line["redriven"] is False

    code, output = broker.exec(["rabbitmq-plugins", "--quiet", "enable", "rabbitmq_shovel"])
    assert code == 0, output
    code, output = broker.exec(
        ["rabbitmqctl", "--quiet", "set_parameter", "shovel", "indexing-replay", _REPLAY_SHOVEL]
    )
    assert code == 0, output

    # The cause is not fixed here, so the moved-back task is dead-lettered again — by a
    # worker that reads the dead-lettering in the message RabbitMQ and the shovel carried.
    # By the id it carries: the broker is the whole session's, and a task an earlier test's
    # worker put off may be due in the queue by now.
    replayed = tmp_path / "replayed.log"
    with worker_process(process_env("fastapi", pg_dsn, jwks_url, broker), replayed):
        (again,) = wait_for(
            lambda: [
                line
                for line in _completion_lines(replayed, "task_dead_lettered")
                if line["request_id"] == "req-dead"
            ],
            until=lambda lines: len(lines) == 1,
            timeout=120,
            what="the dead letter was not moved back to the worker",
            log=replayed,
        )
    assert (again["outcome"], again["redriven"]) == ("TypeError", True)


_AWAY = {"StorageUnavailableError", "ConcurrentUpdateError"}


def test_a_task_the_database_was_away_for_is_retried_through_the_broker(
    tmp_path: Path, pg_dsn: str, superuser_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    """The document held past the worker's lock wait stands in for a database that is away:
    the run's first transaction is rolled back with nothing written, over a conflict — the
    other of the two failures retried. The task comes back through Celery's delayed
    delivery — the worker does not sit on it — and indexes once the document is let go:
    its attempt counted once, the request's id kept."""
    document_id = accept_upload(pg_dsn, broker, _GUIDEBOOK)
    log = tmp_path / "worker.log"
    engine = create_engine(superuser_dsn)
    try:
        with engine.connect() as holder:
            held = holder.begin()
            # The lock as the owner's own transactions take it: bound to that owner, then
            # the adapters' statement.
            holder.execute(
                text("SELECT set_config(:setting, :owner, true)"),
                {"setting": DEFAULT_OWNER_SETTING, "owner": UPLOAD_OWNER},
            )
            holder.execute(text(lock_document_statement(":id")), {"id": document_id})
            with worker_process(process_env("fastapi", pg_dsn, jwks_url, broker), log):
                wait_for(
                    lambda: _completion_lines(log),
                    until=lambda lines: any(line["outcome"] in _AWAY for line in lines),
                    timeout=_INDEXED_WITHIN,
                    what="the run never met the held document",
                    log=log,
                )
                held.rollback()
                row = wait_for(
                    lambda: document_row(superuser_dsn, document_id),
                    until=lambda row: row is not None and row["status"] != "pending",
                    timeout=_INDEXED_WITHIN,
                    what="the task was not retried",
                    log=log,
                )
    finally:
        engine.dispose()

    assert (row["status"], row["attempts"]) == ("indexed", 1), log.read_text()
    lines = _completion_lines(log)
    assert lines[0]["outcome"] in _AWAY
    assert lines[-1]["outcome"] == "success"
    assert {line["request_id"] for line in lines} == {"req-worker"}
    # The pause, spent in a queue of Celery's delayed delivery, is recorded in `x-death`
    # too — and is not a move back from the dead-letter queue.
    assert {line["redriven"] for line in lines} == {False}
    # Measured from the acceptance the publisher stamped: the pause and the first run in.
    assert lines[-1]["since_accepted_ms"] > lines[-1]["duration_ms"] + lines[0]["duration_ms"]
    # The pause is the broker's: Celery's delayed delivery reaches the queue's exchange.
    bindings = broker.exec(
        ["rabbitmqctl", "--quiet", "list_bindings", "source_name", "destination_name"]
    )[1].decode()
    assert f"celery_delayed_delivery\t{QUEUE_NAME}" in bindings.splitlines()
    assert "direct exchange" not in log.read_text().lower()


def test_queued_tasks_outlive_a_restart_of_the_broker(
    tmp_path: Path, pg_dsn: str, superuser_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    document_id = accept_upload(pg_dsn, broker, _GUIDEBOOK)

    broker.get_wrapped_container().restart()
    # The node answers `await_startup` only once it is up enough to be asked at all.
    deadline = time.monotonic() + 120
    while True:
        code, output = broker.exec(["rabbitmqctl", "--quiet", "await_startup"])
        if code == 0:
            break
        assert time.monotonic() < deadline, output
        time.sleep(1)

    log = tmp_path / "worker.log"
    # The address read anew: a restarted container may be given another host port.
    with worker_process(process_env("fastapi", pg_dsn, jwks_url, broker), log):
        row = wait_for(
            lambda: document_row(superuser_dsn, document_id),
            until=lambda row: row is not None and row["status"] != "pending",
            timeout=_INDEXED_WITHIN,
            what="the task did not survive the restart",
            log=log,
        )

    assert row["status"] == "indexed"


def test_a_worker_whose_child_cannot_start_runs_no_task(
    tmp_path: Path, pg_dsn: str, superuser_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    """Connected as a role that bypasses row-level security, the child refuses to start —
    and does not take the task, which would burn its attempts while the worker is broken."""
    superuser = urlsplit(superuser_dsn)
    assert superuser.username and superuser.password
    env = {
        **process_env("fastapi", pg_dsn, jwks_url, broker),
        "POSTGRES_USER": superuser.username,
        "POSTGRES_PASSWORD": superuser.password,
    }
    document_id = accept_upload(pg_dsn, broker, _GUIDEBOOK)

    log = tmp_path / "worker.log"
    with worker_process(env, log):
        wait_for(
            log.read_text,
            until=lambda output: "worker_start_failed" in output,
            timeout=_INDEXED_WITHIN,
            what="the child did not refuse to start",
            log=log,
        )
        row = document_row(superuser_dsn, document_id)

    assert row is not None
    assert (row["status"], row["attempts"]) == ("pending", 0)
    # Unacknowledged, so handed back when the worker went away — a moment after its
    # connection closed, which the broker's count trails.
    wait_for(
        lambda: queued_messages(broker),
        until=lambda count: count == 1,
        timeout=15,
        what="the task was not handed back to the queue",
        log=log,
    )


@pytest.mark.parametrize("stack", ["fastapi", "django"])
def test_importing_the_celery_target_builds_no_engine_and_no_model(
    stack: str, pg_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    """The parent holds configuration only: a pool child forked from a parent that had
    built them would share a database connection, and load the model twice."""
    probe = (
        "import scripts.worker\n"
        "from interface import singletons\n"
        "assert singletons.get_embedding_model.cache_info().currsize == 0, 'model'\n"
        f"if {stack!r} == 'fastapi':\n"
        "    import scripts.worker_fastapi as w\n"
        "    assert w._engine.cache_info().currsize == 0, 'engine'\n"
        "else:\n"
        "    from django.db import connection\n"
        "    assert connection.connection is None, 'connection'\n"
        "print('ok')\n"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe],
        cwd=BACKEND_ROOT,
        env=process_env(stack, pg_dsn, jwks_url, broker),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("ok")


@pytest.mark.parametrize("stack", ["fastapi", "django"])
def test_the_worker_loads_nothing_of_the_http_side(
    stack: str, pg_dsn: str, jwks_url: str, broker: RabbitMqContainer
) -> None:
    """The worker serves no request: it reaches the HTTP side's code only by a wrong
    dependency, and import-linter cannot see the entry points, which are not a package."""
    probe = (
        "import sys\n"
        "import scripts.worker\n"
        "http_side = ('interface.http', 'interface.fastapi', 'interface.django', 'fastapi',\n"
        "             'rest_framework')\n"
        "loaded = sorted(name for name in sys.modules\n"
        "                if any(name == r or name.startswith(r + '.') for r in http_side))\n"
        "print(loaded)\n"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe],
        cwd=BACKEND_ROOT,
        env=process_env(stack, pg_dsn, jwks_url, broker),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().splitlines()[-1] == "[]"
