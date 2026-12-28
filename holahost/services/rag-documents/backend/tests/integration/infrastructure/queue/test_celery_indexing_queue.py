"""The `IndexingQueue` adapter against a real RabbitMQ — what only a broker shows.

A return from `enqueue` is a promise that the task is held, durably, in the queue the
worker reads; a refusal is `IndexingUnavailableError`, within the publish timeout, because
the request holds the document's lock while it waits.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest
from celery import Celery
from kombu.connection import Connection
from testcontainers.community.rabbitmq import RabbitMqContainer
from tests.integration.conftest import broker_url

from application.exceptions import IndexingUnavailableError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.queue.celery_app import (
    INDEXING_PUBLISH_TIMEOUT_SECONDS,
    QUEUE_NAME,
    build_publisher_app,
)
from infrastructure.queue.indexing_queue import CeleryIndexingQueue

pytestmark = pytest.mark.integration

_OWNER = OwnerSubject("user-1")


def rabbitmqctl(broker: RabbitMqContainer, *args: str) -> str:
    code, output = broker.exec(["rabbitmqctl", "--quiet", *args])
    assert code == 0, output
    text: str = output.decode()
    return text


def queues(broker: RabbitMqContainer) -> dict[str, dict[str, Any]]:
    listed = rabbitmqctl(
        broker, "list_queues", "name", "durable", "type", "arguments", "messages",
        "--formatter", "json",
    )  # fmt: skip
    return {queue["name"]: queue for queue in json.loads(listed)}


def purge(broker: RabbitMqContainer) -> None:
    """Empty the queue, but leave it declared: the producer pool is kombu's, process-wide and
    keyed by the broker's URL, and remembers per connection which queues it declared — a
    queue deleted between two tests would be the case `TestAQueueThatIsNotThere` is about."""
    if QUEUE_NAME in queues(broker):
        rabbitmqctl(broker, "purge_queue", QUEUE_NAME)


@pytest.fixture
def app(broker: RabbitMqContainer) -> Iterator[Celery]:
    purge(broker)
    # The application's own: `get_task_app()` builds this one.
    built = build_publisher_app(broker_url(broker))
    try:
        yield built
    finally:
        built.close()
        purge(broker)


def _enqueue(app: Celery) -> str:
    """The task's document, by which `_held` tells this test's tasks from any other's."""
    document_id = DocumentId.new()
    CeleryIndexingQueue(app, request_id="req-1").enqueue(document_id, 1, _OWNER)
    return str(document_id)


def _held(broker: RabbitMqContainer, *documents: str) -> dict[str, int]:
    """How many tasks the queue holds for each of these documents — every message taken
    out, only the test's own counted.

    Not the queue's count. The broker is the session's, and a publish an earlier test made
    to a paused broker sat in the broker's socket and is taken in once it answers again:
    refused to its caller, it lands all the same, and can land after that test's purge.
    And the broker's count of a quorum queue trails a confirmed publish, by seconds at
    times, where the message itself is there to be taken at once."""
    held = dict.fromkeys(documents, 0)
    with Connection(broker_url(broker)) as connection:  # type: ignore[no-untyped-call]
        channel = connection.default_channel
        while (message := channel.basic_get(QUEUE_NAME, no_ack=True)) is not None:
            _args, kwargs, _embed = json.loads(message.body)
            if kwargs["document_id"] in held:
                held[kwargs["document_id"]] += 1
    return held


class TestAConfirmedTask:
    def test_is_held_in_a_durable_quorum_queue_with_no_delivery_limit(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        document = _enqueue(app)

        queue = queues(broker)[QUEUE_NAME]
        assert queue["durable"] is True
        assert queue["type"] == "quorum"
        # Off: RabbitMQ 4 would otherwise drop a task after 20 redeliveries, unrecorded.
        assert "x-delivery-limit" in json.dumps(queue["arguments"])
        assert "-1" in json.dumps(queue["arguments"])
        assert _held(broker, document) == {document: 1}

    def test_is_routed_through_a_topic_exchange_of_the_queue_s_name(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        # Not `direct`, Celery's default: its delayed delivery binds only a topic exchange,
        # and a retry's pause would otherwise be spent holding the worker.
        _enqueue(app)

        exchanges = dict(
            line.split("\t")
            for line in rabbitmqctl(broker, "list_exchanges", "name", "type").splitlines()
            if "\t" in line
        )
        assert exchanges[QUEUE_NAME] == "topic"


class TestABrokerThatDoesNotAnswer:
    def test_is_a_refusal_bounded_by_the_publish_timeout(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        """A broker that went silent — not one that refuses, which fails at once — costs
        three waits, each bounded by the publish timeout: the publish, then the one more
        attempt's two tries to open a connection anew (`indexing_queue`), which a paused
        broker does not answer either."""
        _enqueue(app)  # a connection in the pool, to a broker that then stops answering
        container = broker.get_wrapped_container()
        container.pause()
        try:
            started = time.monotonic()
            with pytest.raises(IndexingUnavailableError):
                _enqueue(app)
            elapsed = time.monotonic() - started
        finally:
            container.unpause()

        assert elapsed < 3 * INDEXING_PUBLISH_TIMEOUT_SECONDS + 1.5

    def test_once_it_answers_again_the_next_publish_goes_through(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        # A blip must cost the uploads during it, not every upload after it.
        before = _enqueue(app)
        container = broker.get_wrapped_container()
        container.pause()
        try:
            with pytest.raises(IndexingUnavailableError):
                _enqueue(app)
        finally:
            container.unpause()

        after = _enqueue(app)

        assert _held(broker, before, after) == {before: 1, after: 1}


class TestABrokerThatClosedTheConnection:
    """The broker went away and came back on its own — it crashed and its restart policy
    brought it back, or an operator restarted it — while the application ran on. The
    connection the producer pool holds is dead, and nothing has told the application: its
    connections carry no heartbeat, so it learns only by using one."""

    def test_the_next_publish_goes_through(self, app: Celery, broker: RabbitMqContainer) -> None:
        # The broker is answering; an upload is not to be refused for a connection that was
        # closed before it came.
        before = _enqueue(app)
        rabbitmqctl(broker, "close_all_connections", "the broker restarted")
        _await_connections_closed(broker)

        after = _enqueue(app)

        # Once each: the attempt on the closed connection did not land as well.
        assert _held(broker, before, after) == {before: 1, after: 1}


def _await_connections_closed(broker: RabbitMqContainer) -> None:
    # Closed on the broker's side, a connection stays listed until its client answers — and
    # an idle client in a pool does not, until it is next used.
    deadline = time.monotonic() + 10
    while open_ := [
        connection
        for connection in json.loads(
            rabbitmqctl(broker, "list_connections", "name", "state", "--formatter", "json")
        )
        if connection["state"] != "closed"
    ]:
        assert time.monotonic() < deadline, f"the broker did not close {open_}"
        time.sleep(0.1)


class TestAQueueThatIsNotThere:
    """Declared by a connection's first publish, then gone — deleted by hand, or lost with
    the broker's data — while the application's connection, which remembers declaring it,
    lives on."""

    def test_does_not_take_a_task_into_nothing(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        _enqueue(app)
        rabbitmqctl(broker, "delete_queue", QUEUE_NAME)

        # Unroutable, returned by the broker: a refusal the caller is told about, not a
        # confirmed publish into no queue.
        with pytest.raises(IndexingUnavailableError):
            _enqueue(app)

    def test_is_declared_again_by_the_next_publish(
        self, app: Celery, broker: RabbitMqContainer
    ) -> None:
        # The refused publish dropped its connection; the next one is a fresh connection,
        # which declares the queue before it publishes. One upload is refused, not all.
        _enqueue(app)
        rabbitmqctl(broker, "delete_queue", QUEUE_NAME)
        with pytest.raises(IndexingUnavailableError):
            _enqueue(app)

        document = _enqueue(app)

        assert _held(broker, document) == {document: 1}
