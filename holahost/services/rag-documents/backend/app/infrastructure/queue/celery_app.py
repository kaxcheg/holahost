"""The task queue as both of the image's processes meet in it: what a message is, which
queue holds it, and how the application publishes one.

The application (`api`) publishes an upload's indexing through `build_publisher_app`
(`indexing_queue.py`); the worker (`worker`) consumes on an application built from
`build_celery_app` with its own way of running added (`interface/worker/app.py`). Both
start from `build_celery_app`, so the two cannot disagree about the queue and the message
they meet in. Written once for both web stacks: nothing here knows a web framework or an
ORM.

What Celery and RabbitMQ carry: holding a task durably, delivering it, delivering it again
when a run did not finish, bringing a task the database was away for back after a pause
(`interface/worker/app.py`), and keeping a task the worker could not run at all
(`DEAD_LETTER_QUEUE_NAME`). The attempt budget is the run's own (`IndexDocumentUseCase`):
it counts the runs a killed process never finished, which no retry of Celery's sees.
"""

from __future__ import annotations

from celery import Celery
from kombu.entity import Exchange, Queue

TASK_NAME = "index_document"
"""The task's name, on the wire. A task queued by one release is run by the next, so it
changes the way a schema does: compatibly, a breaking change split across two releases."""

QUEUE_NAME = "indexing"

DEAD_LETTER_QUEUE_NAME = "indexing.dead"
"""Where a task the worker could not run is kept instead of dropped: an unknown name,
arguments the task does not take, a body that does not decode, an exception outside the
task's guard — a release's defect, each of them. Nobody reads it; an operator fixes the
cause and moves the tasks back (`docs/runbook.md`, "A task in the dead-letter queue")."""

REQUEST_ID_HEADER = "request_id"
"""The message header the request's `X-Request-ID` travels in — not the AMQP
`correlation_id`, which Celery takes for its own task id. The publisher puts it there, the
worker reads it back from the task's request."""

ACCEPTED_AT_HEADER = "accepted_at"
"""The message header that says when the upload was accepted: wall clock, whole
milliseconds since the epoch — the publisher and the worker are two processes, so a
monotonic clock would not compare. The run's line measures from it how long the upload took
to become searchable. Like the request id, it survives a retry and a move back from the
dead-letter queue: Celery copies a retried task's headers, a shovel the message's."""

INDEXING_PUBLISH_TIMEOUT_SECONDS = 2.0
"""How long a publish may take, connecting included. It runs inside the request's
transaction, which holds the document's lock: a broker that does not confirm in this time
is an unreachable one."""


def indexing_queue() -> Queue:
    """The one queue: durable, of the quorum type, and with RabbitMQ's own delivery limit
    switched off — reached through a topic exchange of its own name.

    RabbitMQ 4 drops a quorum queue's message after 20 redeliveries by default, with nobody
    recording why — and a run whose process is killed is redelivered, not retried. The only
    thing that gives up on an upload is the attempt counter, which records why.

    A topic exchange, not Celery's default `direct`: the worker's retry of a task the
    database was away for is published with a delay, and Celery's delayed delivery on
    quorum queues binds only a topic exchange — through a direct one, the delayed task
    would be held by the worker until it is due, the worker idle.

    A task rejected without requeueing goes to `DEAD_LETTER_QUEUE_NAME`, through the
    default exchange, and leaves this queue only once that one confirms it
    (`at-least-once`). That strategy needs the overflow mode that refuses publishes rather
    than dropping the oldest — inert here, with no length limit set.
    """
    return Queue(
        QUEUE_NAME,
        Exchange(QUEUE_NAME, type="topic"),
        routing_key=QUEUE_NAME,
        durable=True,
        queue_arguments={
            "x-queue-type": "quorum",
            "x-delivery-limit": -1,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": DEAD_LETTER_QUEUE_NAME,
            "x-dead-letter-strategy": "at-least-once",
            "x-overflow": "reject-publish",
        },
    )


def dead_letter_queue() -> Queue:
    """The dead-letter queue: durable and of the quorum type, like the queue it serves;
    reached by its name through the default exchange. Declared by the worker — the one
    process that rejects — before it runs a task (`interface/worker/app.py`)."""
    return Queue(
        DEAD_LETTER_QUEUE_NAME,
        Exchange(""),
        routing_key=DEAD_LETTER_QUEUE_NAME,
        durable=True,
        queue_arguments={"x-queue-type": "quorum"},
    )


def build_celery_app(broker_url: str) -> Celery:
    """The Celery application both processes are built on: the queue, the message's form,
    and the broker's confirmation of a publish.

    Lazy: nothing connects until a task is published or a worker starts, so building it
    costs a process nothing and fails nothing.
    """
    app = Celery("rag-documents", broker=broker_url, set_as_current=False)
    app.conf.update(
        task_queues=[indexing_queue()],
        task_default_queue=QUEUE_NAME,
        task_create_missing_queues=False,
        # A publish is confirmed by the broker — a quorum queue requires it, and a return
        # from `enqueue` is a promise that the task is held.
        broker_transport_options={"confirm_publish": True},
        broker_connection_timeout=INDEXING_PUBLISH_TIMEOUT_SECONDS,
        task_serializer="json",
        accept_content=["json"],
        # Nobody reads a task's result: the document is where an upload's outcome lives.
        task_ignore_result=True,
    )
    return app


def build_publisher_app(broker_url: str) -> Celery:
    """The application's side: `build_celery_app`, with every read and write on a broker
    connection bounded by the publish timeout.

    The publish's own `timeout` bounds only the wait for the broker's confirmation, and
    opening a connection is bounded by the connect timeout. Other waits on a connection
    carry no timeout of their own: opening a channel on a connection just opened, and the
    polite close of a broken one — a channel close, then a wait for the broker's reply. A
    broker that stops answering partway — after it took a new connection — would hold the
    request there, with the document's lock, for as long as it is away. Bounded at the
    socket, every such wait fails in time, and the connection is dropped.

    Not the worker's: its consumer waits on the broker for as long as no task comes.
    """
    app = build_celery_app(broker_url)
    app.conf.broker_transport_options = {
        **app.conf.broker_transport_options,
        "read_timeout": INDEXING_PUBLISH_TIMEOUT_SECONDS,
        "write_timeout": INDEXING_PUBLISH_TIMEOUT_SECONDS,
    }
    return app
