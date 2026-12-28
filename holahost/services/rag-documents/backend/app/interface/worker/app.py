"""The worker's Celery application, as either stack's worker entry point builds it.

The peer of a stack's `create_app` for the worker: `scripts/worker_fastapi.py` and
`scripts/worker_django.py` each hand it what is their own — how a pool child prepares what a
run needs, and how one run's storage is composed — and everything else is here, once.

On top of the queue and the message both processes share (`infrastructure/queue/`), this is
how the worker runs: when it acknowledges a message, how long a run may take, how many run
at once, how a pool child starts. None of it is the publisher's business.

The parent process holds configuration only. Each pool child builds the database handle,
the check that its role cannot bypass row-level security and the embedding model when it
starts (`worker_process_init`), and a child that cannot build them exits instead of serving:
Celery swallows what a receiver of that signal raises, and a child that went on would take
tasks it cannot run, each burning an attempt of its upload. Under a misconfigured worker
uploads wait `pending` instead.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping
from typing import Any

from celery import Celery, Task, bootsteps
from celery.signals import task_failure, task_rejected, task_unknown, worker_process_init
from kombu.message import Message

from config.logging import log_event
from infrastructure.queue.celery_app import (
    ACCEPTED_AT_HEADER,
    QUEUE_NAME,
    REQUEST_ID_HEADER,
    TASK_NAME,
    build_celery_app,
    dead_letter_queue,
)
from interface.singletons import get_chunker, get_embedding_model, get_parser
from interface.worker.index_document import (
    RETRIED_FAILURES,
    TASK_ROUTE,
    RunStorage,
    index_document,
)

INDEXING_HARD_TIME_LIMIT_SECONDS = 660
"""The backstop for a run stuck inside one call, where its own clock cannot be asked: the
pool kills the child and the broker delivers the task again. A minute above the run's own
limit (`application.limits.INDEXING_TIME_LIMIT_SECONDS`), and under RabbitMQ's
acknowledgement timeout (30 min), past which the broker would take the task back itself."""

RETRY_MAX_PAUSE_SECONDS = 60
"""The longest pause before a task the database was away for runs again. The pause starts
at a second and doubles, each one drawn at random up to its bound so that the tasks of one
outage do not all come back at once; there is no count limit, since nothing can be
recorded while the database is away. The pause is spent in RabbitMQ — Celery publishes the
task again through its delayed-delivery queues — not in the worker, which goes on to the
next task."""

CHILD_START_TIMEOUT_SECONDS = 300.0
"""How long the pool's child may take to start before Celery kills it — a few seconds by
default. The child loads the embedding model, and a cold load downloads it first."""

_CELERY_LOGGERS = ("celery", "kombu", "amqp")


def build_worker_app(
    broker_url: str,
    *,
    prepare_child: Callable[[], None],
    storage: Callable[[], RunStorage],
) -> Celery:
    """The Celery application a worker runs: the queue's configuration, how the worker
    runs, the indexing task, and the preparation of each pool child.

    :param prepare_child: Builds, in a pool child, what a run needs; raises if it cannot.
    :param storage: One run's storage, composed by the stack — called once per run, in the
        child, after `prepare_child`. It only puts adapters together over what
        `prepare_child` built, and must not fail: what it raised would leave the task
        function's guard, and Celery drops a task that raises.
    """
    _quieten_celery_loggers()
    app = build_celery_app(broker_url)
    app.conf.update(
        # The broker may be up later than the worker: it waits for it rather than exits.
        broker_connection_retry_on_startup=True,
        # Acknowledged after the run, so a run whose process died is delivered again —
        # killed by the hard limit or lost with its child alike, and never acknowledged on
        # a time-out.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        # Not `task_acks_on_failure_or_timeout`: deprecated by Celery 6 and removed by 7,
        # after which these two would be left to their defaults, which acknowledge.
        task_acks_on_failure=False,
        task_acks_on_timeout=False,
        task_time_limit=INDEXING_HARD_TIME_LIMIT_SECONDS,
        # One process, one task at a time: a second message is not taken while one runs.
        worker_concurrency=1,
        worker_prefetch_multiplier=1,
        worker_proc_alive_timeout=CHILD_START_TIMEOUT_SECONDS,
        # The service's JSON logger stays the root logger's, and the process's output is
        # not redirected into Celery's: what Celery writes itself goes past the log
        # allowlist, so its loggers are quietened instead.
        worker_hijack_root_logger=False,
        worker_redirect_stdouts=False,
        # Nothing controls or watches the worker over the broker; the topology is the one
        # queue and the queues of Celery's own delayed delivery, which a retry's pause
        # is spent in.
        worker_enable_remote_control=False,
        worker_send_task_events=False,
    )

    # Not shared: Celery would otherwise register the task with every application in the
    # process, and a second worker application — the other stack's, in one test process —
    # would run the first one's closure, over the first one's storage.
    #
    # A database that is away is retried whole: the retry is a new message with the same
    # values and headers, published before this one is acknowledged. What the failed
    # transaction would have written is not there; a run that failed after counting its
    # attempt counts another when it starts again.
    @app.task(  # type: ignore[untyped-decorator]
        name=TASK_NAME,
        bind=True,
        shared=False,
        autoretry_for=RETRIED_FAILURES,
        retry_backoff=True,
        retry_backoff_max=RETRY_MAX_PAUSE_SECONDS,
        retry_jitter=True,
        max_retries=None,
    )
    def _index_document(task: Task, *, document_id: str, version: int, owner: str) -> None:
        # The request's id and the acceptance time ride in message headers; Celery hands
        # the task every header not its own as `request.headers` — RabbitMQ's `x-death`
        # included.
        headers = task.request.headers or {}
        index_document(
            document_id=document_id,
            version=version,
            owner=owner,
            request_id=headers.get(REQUEST_ID_HEADER),
            accepted_at=_accepted_at(headers),
            redriven=_redriven(headers),
            storage=storage(),
            parser=get_parser(),
            chunker=get_chunker(),
            embedder=get_embedding_model(),
        )

    # What Celery rejects without requeueing goes to the dead-letter queue (`indexing_queue`):
    # a task that raised past its guard (`task_failure` — any other exception is retried
    # by `autoretry_for`, and the run's own are recorded), a task of a name this worker does
    # not know (`task_unknown`), a message it cannot read (`task_rejected`). Each is told
    # in a line of the worker's own, for the alarm: Celery's lines are not let through.
    def _on_failure(
        sender: Task, exception: BaseException, kwargs: dict[str, object] | None = None, **_: object
    ) -> None:
        headers = sender.request.headers or {}
        _dead_lettered(exception, headers, kwargs or {})

    def _on_rejected(
        sender: object, message: Message, exc: BaseException | None = None, **_: object
    ) -> None:
        if getattr(sender, "app", None) is app:
            _dead_lettered(exc, message.headers or {}, {})

    # Strong references, as for `_prepare` below.
    task_failure.connect(_on_failure, sender=_index_document, weak=False)
    task_unknown.connect(_on_rejected, weak=False)
    task_rejected.connect(_on_rejected, weak=False)
    app.steps["consumer"].add(DeclareDeadLetterQueue)

    def _prepare(**_: object) -> None:
        started = time.monotonic()
        try:
            prepare_child()
            # Built now, not by the first run: there it would raise past the task
            # function's guard, and Celery drops a task that raises — its upload `pending`
            # for ever. A run then only reads them back from the cache.
            get_parser()
            get_chunker()
            get_embedding_model()
        except Exception as e:
            log_event(
                "worker_start_failed",
                level=logging.ERROR,
                error_reason=f"{type(e).__name__}: {e}",
            )
            os._exit(1)
        log_event("startup_completed", duration_ms=(time.monotonic() - started) * 1000)

    # Strong reference: the receiver is a closure nothing else holds.
    worker_process_init.connect(_prepare, weak=False)
    return app


class DeclareDeadLetterQueue(bootsteps.StartStopStep):  # type: ignore[misc]
    """Declares the dead-letter queue on the worker's connection, each time its consumer
    starts — before the event loop runs a task. Nothing else declares it: Celery declares
    the queues a worker reads, the application the one it publishes to. A task
    dead-lettered before it exists waits in its queue until it does (`at-least-once`)."""

    requires = ("celery.worker.consumer.tasks:Tasks",)

    def start(self, c: Any) -> None:
        dead_letter_queue()(c.connection.default_channel).declare()  # type: ignore[no-untyped-call]


def _dead_lettered(
    error: BaseException | None, headers: Mapping[str, object], kwargs: Mapping[str, object]
) -> None:
    """The line for one task moved to the dead-letter queue, with what its message named."""
    owner, document_id, version = (kwargs.get(key) for key in ("owner", "document_id", "version"))
    request_id = headers.get(REQUEST_ID_HEADER)
    log_event(
        "task_dead_lettered",
        level=logging.ERROR,
        route=TASK_ROUTE,
        outcome=type(error).__name__ if error is not None else "UnreadableMessage",
        request_id=request_id if isinstance(request_id, str) else None,
        sub=owner if isinstance(owner, str) else None,
        document_id=document_id if isinstance(document_id, str) else None,
        version=version if isinstance(version, int) else None,
        redriven=_redriven(headers),
        error_reason=f"{type(error).__name__}: {error}" if error is not None else None,
    )


def _accepted_at(headers: Mapping[str, object]) -> float | None:
    """When the task's upload was accepted, in seconds since the epoch; `None` if the
    message does not say — queued before the header existed, or by hand."""
    stamp = headers.get(ACCEPTED_AT_HEADER)
    if isinstance(stamp, bool) or not isinstance(stamp, int | float):
        return None
    return stamp / 1000


def _redriven(headers: Mapping[str, object]) -> bool:
    """Whether the message was moved back from the dead-letter queue.

    RabbitMQ records every dead-lettering of a message in its `x-death` header, and a shovel
    moving it back keeps the header. A retry's pause is recorded there too — an expiry from
    a queue of Celery's delayed delivery — so it is the indexing queue's rejection that is
    looked for. Celery drops `x-death` from a task it retries: a redriven task that the
    database is then away for runs again as a first delivery.
    """
    deaths = headers.get("x-death")
    return isinstance(deaths, list) and any(
        isinstance(death, Mapping)
        and death.get("queue") == QUEUE_NAME
        and death.get("reason") == "rejected"
        for death in deaths
    )


def _quieten_celery_loggers() -> None:
    """Celery's, kombu's and py-amqp's own loggers write free-form lines past the log
    allowlist; only warnings and errors get through — a broker that cannot be reached, a
    child that was lost. What a run came to is the task's own `op_completed` line."""
    for name in _CELERY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
