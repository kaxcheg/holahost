from __future__ import annotations

from holahost_sqlalchemy import SqlAlchemyUnitOfWork, translate_db_errors
from sqlalchemy import Connection, select

from application.ports.vector import SearchHit, SimilarityScore
from domain.value_objects.chunk_id import ChunkId
from domain.value_objects.document_id import DocumentId
from domain.value_objects.embedding import Embedding
from domain.value_objects.page_number import PageNumber
from infrastructure.db.sqlalchemy import schema


class SqlAlchemyVectorSearch:
    """Adapter for the `VectorSearch` port — one SQL query per call, no lock: a single
    `SELECT ... ORDER BY ... LIMIT` is atomic under Postgres's own snapshot semantics,
    so a concurrent replace is seen entirely-before or entirely-after, never mixed.
    Runs on `uow.active_connection`, same as `SqlAlchemyDocumentsRepo`.

    Knows no owner: the query below does not filter by one, and sees the chunks of the
    owner the use case scoped the transaction to (`SqlAlchemyOwnerScope`) and no others.
    """

    def __init__(self, uow: SqlAlchemyUnitOfWork) -> None:
        self._uow = uow

    def _connection(self) -> Connection:
        return self._uow.connection()

    def top_k(
        self, document_id: DocumentId, query: Embedding, k: int, threshold: float
    ) -> list[SearchHit]:
        conn = self._connection()
        vector = list(query.value)
        distance = schema.chunks.c.embedding.cosine_distance(vector)
        max_distance = 1.0 - threshold
        stmt = (
            select(
                schema.chunks.c.id,
                schema.chunks.c.text,
                schema.chunks.c.page,
                distance.label("distance"),
            )
            .where(schema.chunks.c.document_id == document_id, distance <= max_distance)
            .order_by(distance.asc())
            .limit(k)
        )
        with translate_db_errors():
            rows = conn.execute(stmt).mappings().all()
        return [
            SearchHit(
                chunk_id=ChunkId(bytes=row["id"].bytes),
                text=row["text"],
                page=PageNumber(row["page"]),
                score=SimilarityScore(1.0 - row["distance"]),
            )
            for row in rows
        ]
