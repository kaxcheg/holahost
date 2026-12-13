"""Protocol for similarity search over a document's chunks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from domain.exceptions import DomainValidationError
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.document_id import DocumentId
from domain.value_objects.embedding import Embedding
from domain.value_objects.page_number import PageNumber


@dataclass(frozen=True, slots=True)
class SimilarityScore:
    """Cosine similarity between two L2-normalized vectors — in [-1, 1].

    An application-layer pipeline-transit type, not a domain value object: it belongs
    to the query↔chunk pair, not to any persisted entity, and never becomes a `Chunk`
    field — it exists only to carry a computed value alongside a `SearchHit`.

    :param value: The cosine similarity.
    """

    value: float

    def __post_init__(self) -> None:
        # Search-time computed, not client input — out-of-range is an internal
        # defect, so `field` stays None.
        if not (-1.0 <= self.value <= 1.0):
            raise DomainValidationError("SimilarityScore must be in range [-1, 1]")


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A single chunk returned by :meth:`VectorSearch.top_k`, with its similarity score.

    A projection, not a duplicate of ``Chunk``: the entity's invariant forces it to
    carry its embedding, which a search response has no reason to return, so
    ``VectorSearch`` hands back this narrower shape instead of the entity itself.
    """

    chunk_id: ChunkId
    text: str
    page: PageNumber
    score: SimilarityScore


class VectorSearch(Protocol):
    """Cosine-similarity search over one document's chunks — the read side of Chunk,
    where ``DocumentsRepo`` is the write side. Its own port despite ``Chunk`` having no
    repo of its own: it returns a narrow projection (``SearchHit``) and never reconstructs
    the entity, so it is not a chunk repository to fold into the aggregate's.

    Knows no owner, on the same terms as ``DocumentsRepo``: the call is made inside an
    open unit of work whose transaction the use case has scoped (``OwnerScope.bind``).
    """

    def top_k(
        self, document_id: DocumentId, query: Embedding, k: int, threshold: float
    ) -> list[SearchHit]:
        """Return up to ``k`` chunks of ``document_id`` most similar to ``query``,
        within the transaction's owner scope.

        Args:
            document_id: The document to search within.
            query: The (already L2-normalized) query embedding.
            k: Maximum number of hits to return.
            threshold: Minimum cosine similarity; less-similar chunks are excluded.

        Returns:
            Hits sorted by descending similarity, capped at ``k``. Empty if nothing
            clears ``threshold``, or if ``document_id`` belongs to another owner —
            a valid, non-error result either way.

        Raises:
            StorageUnavailableError: the database is unreachable or timed out.
            ConcurrentUpdateError: a concurrent write conflicted with this read.
            IntegrityError: a stored invariant was violated (internal defect).
        """
        ...
