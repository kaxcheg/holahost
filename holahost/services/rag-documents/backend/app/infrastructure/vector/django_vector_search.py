from __future__ import annotations

from holahost_django import DjangoUnitOfWork, bind_rls_owner, translate_db_errors
from pgvector.django import CosineDistance

from application.ports.vector import SearchHit, SimilarityScore, VectorSearch
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.document_id import DocumentId
from domain.value_objects.embedding import Embedding
from domain.value_objects.page_number import PageNumber
from infrastructure.db.django.models import ChunkRow


class DjangoVectorSearch(VectorSearch):
    """Adapter for the `VectorSearch` port over Django ORM — one query per call, no lock:
    a single `SELECT ... ORDER BY ... LIMIT` is atomic under Postgres's own snapshot
    semantics, so a concurrent replace is seen entirely-before or entirely-after, never
    mixed. Runs in the unit of work's transaction, same as `DjangoDocumentsRepo`.

    Owner isolation is enforced by Postgres RLS, bound per call via `_bind_owner()` — the
    query below does not filter by owner itself.
    """

    _uow: DjangoUnitOfWork  # narrows the inherited attribute for this adapter

    def _bind_owner(self) -> None:
        bind_rls_owner(self._uow.connection(), self._owner.value)

    def _top_k_impl(
        self, document_id: DocumentId, query: Embedding, k: int, threshold: float
    ) -> list[SearchHit]:
        max_distance = 1.0 - threshold
        rows = (
            ChunkRow.objects.filter(document_id=document_id)
            .annotate(distance=CosineDistance("embedding", list(query.value)))
            .filter(distance__lte=max_distance)
            .order_by("distance")
            .values_list("id", "text", "page", "distance")[:k]
        )
        with translate_db_errors():
            found = list(rows)
        return [
            SearchHit(
                chunk_id=ChunkId(bytes=chunk_id.bytes),
                text=text,
                page=PageNumber(page),
                score=SimilarityScore(1.0 - distance),
            )
            for chunk_id, text, page, distance in found
        ]
