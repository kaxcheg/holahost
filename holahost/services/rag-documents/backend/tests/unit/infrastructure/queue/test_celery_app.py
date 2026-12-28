"""The queues as both processes declare them — what RabbitMQ is told about each, with no
broker. What the broker makes of it is `tests/integration/scripts/test_worker_command.py`'s.
"""

from __future__ import annotations

from typing import Any

from infrastructure.queue.celery_app import (
    DEAD_LETTER_QUEUE_NAME,
    QUEUE_NAME,
    dead_letter_queue,
    indexing_queue,
)


class TestTheIndexingQueue:
    def test_sends_a_task_rejected_without_requeueing_to_the_dead_letter_queue(self) -> None:
        queue: Any = indexing_queue()  # kombu sets its attributes dynamically
        arguments = queue.queue_arguments
        assert arguments["x-dead-letter-exchange"] == ""  # the default: by the queue's name
        assert arguments["x-dead-letter-routing-key"] == DEAD_LETTER_QUEUE_NAME
        # Confirmed by the dead-letter queue before it leaves this one, which needs the
        # overflow mode that refuses publishes — inert, with no length limit set.
        assert arguments["x-dead-letter-strategy"] == "at-least-once"
        assert arguments["x-overflow"] == "reject-publish"
        assert "x-max-length" not in arguments


class TestTheDeadLetterQueue:
    def test_is_a_durable_quorum_queue_of_its_own(self) -> None:
        queue: Any = dead_letter_queue()  # kombu sets its attributes dynamically

        assert queue.name == DEAD_LETTER_QUEUE_NAME != QUEUE_NAME
        assert queue.durable
        assert queue.queue_arguments == {"x-queue-type": "quorum"}
