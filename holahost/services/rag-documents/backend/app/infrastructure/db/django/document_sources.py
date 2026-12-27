from __future__ import annotations

from holahost_django import translate_db_errors

from application.ports.sources import SourceFile
from domain.value_objects.document_id import DocumentId
from domain.value_objects.mime_type import MimeType
from infrastructure.db.django.models import DocumentSourceRow


class DjangoDocumentSources:
    """Adapter for the `DocumentSources` port (application/ports/sources.py) over Django
    ORM — the files a document's uploads were made from, one row per
    `(document_id, version)`.

    The same contract, statement for statement, as `SqlAlchemyDocumentSources`. Like
    `DjangoDocumentsRepo` beside it, it holds no unit of work: a statement lands in
    whatever transaction the use case has open on the thread.

    Knows no owner and filters by none in its own queries: isolation is Postgres RLS, on
    the transaction the use case scoped through `DjangoOwnerScope`. `document_sources` has
    no owner column; a row is visible, and writable, exactly when its document is. A file
    of another owner's document is invisible to `get`, untouched by `delete` and
    `delete_others`, and refused on `put` by the policy's `WITH CHECK` — an
    `IntegrityError`.

    Takes no lock: the caller holds the document's (see the port).
    """

    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None:
        with translate_db_errors():
            DocumentSourceRow.objects.create(
                document_id=document_id,
                version=version,
                mime_type=source.mime_type.value,
                content=source.content,
            )

    def get(self, document_id: DocumentId, version: int) -> SourceFile | None:
        rows = DocumentSourceRow.objects.filter(document_id=document_id, version=version)
        with translate_db_errors():
            row = rows.values_list("mime_type", "content").first()
        if row is None:
            return None
        mime_type, content = row
        # The driver may hand a `bytea` back as a `memoryview`.
        return SourceFile(MimeType(mime_type), bytes(content))

    def delete(self, document_id: DocumentId, version: int) -> None:
        with translate_db_errors():
            DocumentSourceRow.objects.filter(document_id=document_id, version=version).delete()

    def delete_others(self, document_id: DocumentId, version: int) -> None:
        with translate_db_errors():
            DocumentSourceRow.objects.filter(document_id=document_id).exclude(
                version=version
            ).delete()
