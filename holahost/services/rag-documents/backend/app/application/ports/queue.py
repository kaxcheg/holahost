"""Port for the queue an upload's indexing waits in."""

from __future__ import annotations

from typing import Protocol

from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject


class IndexingQueue(Protocol):
    """Queues the indexing of one upload, for the worker to run (`IndexDocumentUseCase`).

    Called inside the transaction that makes the upload pending, after its writes and
    before its commit: the queue holds the tasks, and there is no table of them. A refusal
    here leaves the transaction to roll the upload back; a commit that fails after a
    publish leaves a task for an upload that does not exist, which the worker drops.

    The task carries exactly the three values `enqueue` takes. The request's id travels
    with it too, put there by the adapter — which is built per request — so the use case
    never sees it.

    Concurrency: safe to call from several of the process's threads at once; how is the
    adapter's business. It takes no database lock, but it runs while its caller holds the
    document's: its timeout is what bounds for how long.
    """

    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None:
        """Queue the indexing of upload `version` of `document_id`.

        Returns only once the broker has confirmed it holds the task durably, in the queue
        the worker reads: a return is a promise that the upload will reach the worker.

        Raises:
            IndexingUnavailableError: the broker is unreachable, refused the task, or did
                not confirm it in time. An application error, answered `503`; the use case
                lets it through, and its `with` rolls the upload back.
        """
        ...
