"""Find relevant chunks for a query."""

from __future__ import annotations

from application.dto.search import SearchCmd, SearchHitView, SearchResult
from application.exceptions import DocumentNotReadyError, InvalidPayloadError, NotFoundError
from application.ports.embedding import EmbeddingModel
from application.ports.owner_scope import OwnerScope
from application.ports.repos import DocumentsRepo
from application.ports.uow import UnitOfWork
from application.ports.vector import VectorSearch
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject


class SearchDocumentUseCase:
    """Embed the query and return its top-K most similar chunks.

    The three search parameters are injected rather than read from module constants:
    all three are environment configuration, and the threshold in particular is
    provisional until calibrated on real documents. They are wired from `Settings` in
    the composition root, the only layer allowed to know `Settings` exists.
    """

    def __init__(
        self,
        *,
        documents_repo: DocumentsRepo,
        embedder: EmbeddingModel,
        vector_search: VectorSearch,
        owner_scope: OwnerScope,
        uow: UnitOfWork,
        top_k: int,
        similarity_threshold: float,
        max_query_length: int,
    ) -> None:
        self.documents_repo = documents_repo
        self.embedder = embedder
        self.vector_search = vector_search
        self.owner_scope = owner_scope
        self.uow = uow
        self.top_k = top_k
        self.similarity_threshold = similarity_threshold
        self.max_query_length = max_query_length

    def execute(self, cmd: SearchCmd) -> SearchResult:
        """Search `cmd.document_id` for chunks relevant to `cmd.query`.

        An empty result is a valid outcome (no chunk cleared `similarity_threshold`),
        not an error.

        :raises DomainValidationError: with `field` unset — a VO invariant no caller
            input could have violated. Passed through deliberately: nothing here can turn
            an internal defect into a client-fixable answer, and the interface layer
            answers `500` with the reason in the log alone.
        :raises NotFoundError: the document does not exist, or belongs to another owner.
            Checked by a statement of its own, before the search's: a document deleted
            between the two answers `200 {"chunks": []}` — the "nothing cleared the
            threshold" signal — instead of the `404` it owes. Accepted (README, "READ
            COMMITTED is enough").
        :raises DocumentNotReadyError: nothing of the document has been indexed yet — its
            first upload is pending or failed. Carries the status, which tells the caller
            whether to come back or to replace it.
        :raises InvalidPayloadError: `cmd.query` is empty or exceeds `max_query_length`.
            Checked before any database work: judging it needs nothing from storage.
        :raises EmbeddingFailedError: conscious pass-through.
        :raises StorageUnavailableError: conscious pass-through.
        :raises ConcurrentUpdateError: conscious pass-through — a plain read, not
            retried.
        :raises IntegrityError: conscious pass-through.
        """
        owner = OwnerSubject(cmd.owner)
        document_id = DocumentId.from_str(cmd.document_id)

        # Ahead of everything else: this needs no model and no connection to decide.
        if not cmd.query.strip() or len(cmd.query) > self.max_query_length:
            raise InvalidPayloadError(field="query", limit=self.max_query_length)

        # Outside any transaction, as in the ingest pipeline: CPU-bound work
        # must not hold a pooled connection. It runs before the ownership check, so a
        # missing document costs one embedding — bounded by the read rate limit, and the
        # price of the check and the search sharing one transaction below.
        query_embedding = self.embedder.embed_query(cmd.query)

        # One transaction for both reads: two would cost two pool checkouts and two owner
        # bindings per search against a 500 ms budget. Still two statements, so two
        # snapshots (see `:raises NotFoundError:`).
        #
        # No lock: search accepts a stale-but-consistent result during a concurrent
        # replace rather than blocking the hot path. The ownership pre-check only tells
        # 404 apart from "nothing matched" — the transaction's scope covers `top_k` either
        # way.
        with self.uow:
            self.owner_scope.bind(owner)
            document = self.documents_repo.get(document_id)
            if document is None:
                raise NotFoundError
            # The chunk count decides, not the status: a document pending or failed after
            # a replacement still serves what it was indexed into before.
            if document.chunk_count == 0:
                raise DocumentNotReadyError(status=document.status.value)
            hits = self.vector_search.top_k(
                document_id, query_embedding, self.top_k, self.similarity_threshold
            )

        return SearchResult(
            hits=[
                SearchHitView(
                    chunk_id=str(hit.chunk_id),
                    text=hit.text,
                    page=hit.page.value,
                    score=hit.score.value,
                )
                for hit in hits
            ]
        )
