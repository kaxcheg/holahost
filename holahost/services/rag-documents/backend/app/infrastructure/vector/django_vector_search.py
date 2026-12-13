from __future__ import annotations

from holahost_django import translate_db_errors
from pgvector.django import CosineDistance

from application.ports.vector import SearchHit, SimilarityScore
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.document_id import DocumentId
from domain.value_objects.embedding import Embedding
from domain.value_objects.page_number import PageNumber
from infrastructure.db.django.models import ChunkRow


class DjangoVectorSearch:
    """Adapter for the `VectorSearch` port over Django ORM — one query per call, no lock:
    a single `SELECT ... ORDER BY ... LIMIT` is atomic under Postgres's own snapshot
    semantics, so a concurrent replace is seen entirely-before or entirely-after, never
    mixed. Runs in the transaction the use case has open on the thread, same as
    `DjangoDocumentsRepo`.

    Knows no owner: the query below does not filter by one, and sees the chunks of the
    owner the use case scoped the transaction to (`DjangoOwnerScope`) and no others.
    """

    def top_k(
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
