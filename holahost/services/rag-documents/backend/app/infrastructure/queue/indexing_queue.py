"""`IndexingQueue` over Celery and RabbitMQ — written once, for both web stacks."""

from __future__ import annotations

import time

from amqp.exceptions import AMQPError, MessageNacked
from celery import Celery
from kombu.exceptions import KombuError

from application.exceptions import IndexingUnavailableError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.queue.celery_app import (
    ACCEPTED_AT_HEADER,
    INDEXING_PUBLISH_TIMEOUT_SECONDS,
    QUEUE_NAME,
    REQUEST_ID_HEADER,
    TASK_NAME,
)

_BROKER_FAILURES = (KombuError, AMQPError, MessageNacked, OSError)

# One more attempt, at once, on a connection opened anew — for a connection the pool held
# that the broker closed meanwhile: it restarted on its own, or an operator closed its
# connections. Nothing tells an idle connection (it carries no heartbeat), so the publish
# that next takes it is the first to learn. Only one, and with no pause: the request holds
# the document's lock while this runs, and a broker that is really away refuses the second
# attempt as it refused the first — a refused connection at once, a silent broker within
# the publish timeout per wait (`INDEXING_PUBLISH_TIMEOUT_SECONDS` bounds the confirmation,
# the connect and every socket read — `celery_app`).
_ONE_MORE_ATTEMPT = {"max_retries": 1, "interval_start": 0, "interval_step": 0, "interval_max": 0}


class CeleryIndexingQueue:
    """Publishes an upload's indexing and returns once the broker has confirmed it.

    Built per request, around the process's one Celery application, so that the request's
    id rides along without the use case seeing it.

    Thread-safe: each publish takes a connection from the application's producer pool and
    gives it back.
    """

    def __init__(self, app: Celery, *, request_id: str | None) -> None:
        self._app = app
        self._request_id = request_id

    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None:
        try:
            self._app.send_task(
                TASK_NAME,
                kwargs={"document_id": str(document_id), "version": version, "owner": owner.value},
                # Declared on the first publish of a connection, with its arguments: a
                # queue that is not there is created, not published past.
                queue=QUEUE_NAME,
                headers={
                    REQUEST_ID_HEADER: self._request_id,
                    # Stamped at the publish, inside the request's transaction: the upload
                    # is accepted at its commit, a few milliseconds later.
                    ACCEPTED_AT_HEADER: int(time.time() * 1000),
                },
                retry=True,
                retry_policy=_ONE_MORE_ATTEMPT,
                timeout=INDEXING_PUBLISH_TIMEOUT_SECONDS,
                confirm_timeout=INDEXING_PUBLISH_TIMEOUT_SECONDS,
                # A message the broker cannot route is returned, and the return raises —
                # a confirmed publish into no queue would be the promise broken.
                mandatory=True,
            )
        except _BROKER_FAILURES as e:
            raise IndexingUnavailableError from e
