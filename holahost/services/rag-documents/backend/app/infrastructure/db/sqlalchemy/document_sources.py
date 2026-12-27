from __future__ import annotations

# The statement constructors go by `sa.`: imported by name, `delete` would read as this
# adapter's own method of the same name.
import sqlalchemy as sa
from holahost_sqlalchemy import SqlAlchemyUnitOfWork, translate_db_errors
from sqlalchemy import Connection

from application.ports.sources import SourceFile
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType
from infrastructure.db.sqlalchemy import schema


class SqlAlchemyDocumentSources:
    """Adapter for the `DocumentSources` port (application/ports/sources.py) — the files a
    document's uploads were made from, one row per `(document_id, version)`. Runs on the
    unit of work's connection, like `SqlAlchemyDocumentsRepo` beside it: every call
    happens inside an active transaction.

    Knows no owner and filters by none in its own SQL: isolation is Postgres RLS, on the
    transaction the use case scoped through `SqlAlchemyOwnerScope`. `document_sources` has
    no owner column; a row is visible, and writable, exactly when its document is. A file
    of another owner's document is invisible to `get`, untouched by `delete` and
    `delete_others`, and refused on `put` by the policy's `WITH CHECK` — an
    `IntegrityError`.

    Takes no lock: the caller holds the document's (see the port).
    """

    def __init__(self, uow: SqlAlchemyUnitOfWork) -> None:
        self._uow = uow

    def _connection(self) -> Connection:
        return self._uow.connection()

    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None:
        with translate_db_errors():
            self._connection().execute(
                sa.insert(schema.document_sources).values(
                    document_id=document_id,
                    version=version,
                    mime_type=source.mime_type.value,
                    content=source.content,
                )
            )

    def get(self, document_id: DocumentId, version: int) -> SourceFile | None:
        table = schema.document_sources
        stmt = sa.select(table.c.mime_type, table.c.content).where(
            table.c.document_id == document_id, table.c.version == version
        )
        with translate_db_errors():
            row = self._connection().execute(stmt).one_or_none()
        if row is None:
            return None
        return SourceFile(MimeType(row.mime_type), bytes(row.content))

    def delete(self, document_id: DocumentId, version: int) -> None:
        table = schema.document_sources
        with translate_db_errors():
            self._connection().execute(
                sa.delete(table).where(
                    table.c.document_id == document_id, table.c.version == version
                )
            )

    def delete_others(self, document_id: DocumentId, version: int) -> None:
        table = schema.document_sources
        with translate_db_errors():
            self._connection().execute(
                sa.delete(table).where(
                    table.c.document_id == document_id, table.c.version != version
                )
            )
