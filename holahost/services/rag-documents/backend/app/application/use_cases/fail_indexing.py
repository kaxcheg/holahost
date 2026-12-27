"""End one upload `failed` (spec §8.6, step 6.9)."""

from __future__ import annotations

from application.dto.documents import FailureView
from application.dto.indexing import FailIndexingCmd, IndexingOutcome, IndexingResult
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.sources import DocumentSources
from application.ports.uow import UnitOfWork
from application.use_cases._indexing import is_current
from domain.value_objects.document_id import DocumentId
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.owner_subject import OwnerSubject


class FailIndexingUseCase:
    """The one way an upload ends `failed`. The task calls it with the refusal a run
    raised — of the file, of the run's time limit, of the attempt cap — or with
    `InternalError` for a run that ended in something nobody foresaw. Under the same check
    as every write of the worker, so a late failure never marks a newer upload `failed`."""

    def __init__(
        self,
        *,
        documents_repo: DocumentsRepo,
        document_sources: DocumentSources,
        owner_scope: OwnerScope,
        uow: UnitOfWork,
    ) -> None:
        self.documents_repo = documents_repo
        self.document_sources = document_sources
        self.owner_scope = owner_scope
        self.uow = uow

    def execute(self, cmd: FailIndexingCmd) -> IndexingResult:
        """One transaction: the check, the failure, and the upload's file deleted — it will
        not be indexed again. What a search serves, if anything, is untouched.

        Returns `FAILED` when the failure was recorded, `SKIPPED` when the check found the
        upload superseded, finished or gone — and then nothing was written.

        :raises DomainValidationError: conscious pass-through — `cmd.code` is blank, or a
            value in `cmd.details` is not a JSON scalar: the caller's defect.
        :raises StorageUnavailableError, ConcurrentUpdateError: conscious pass-through —
            the transaction was rolled back; the task is retried whole.
        :raises IntegrityError: conscious pass-through — a defect.
        """
        document_id = DocumentId.from_str(cmd.document_id)
        failure = IndexingFailure(cmd.code, cmd.details)
        with self.uow:
            self.owner_scope.bind(OwnerSubject(cmd.owner))
            document = self.documents_repo.get(document_id, lock=True)
            if not is_current(document, cmd.version):
                return IndexingResult(IndexingOutcome.SKIPPED)
            document.fail(cmd.version, failure)
            self.documents_repo.update(document)
            self.document_sources.delete(document_id, cmd.version)
        return IndexingResult(
            IndexingOutcome.FAILED, attempt=document.attempts, failure=FailureView.of(failure)
        )
