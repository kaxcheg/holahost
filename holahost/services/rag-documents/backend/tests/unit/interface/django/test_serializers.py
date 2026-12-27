"""Unit tests for the interface layer's DRF serializers. Their peer is
`tests/unit/interface/fastapi/test_schemas.py`, which holds the Pydantic models to the same
shapes.

The serializers are imported inside the tests: Django REST Framework reads Django's
settings as it loads, and `ensure_django` sets them first.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tests._support.django import ensure_django

from application.dto.documents import DocumentView, FailureView
from application.dto.search import SearchHitView, SearchResult
from domain.value_objects.document_status import DocumentStatus


class TestDocumentSerializer:
    def test_writes_only_the_statuses_the_domain_has(self) -> None:
        ensure_django()
        from interface.django.serializers import DocumentSerializer

        field = DocumentSerializer().fields["status"]

        assert list(getattr(field, "choices", {})) == [status.value for status in DocumentStatus]

    def test_a_view_round_trips_all_fields(self) -> None:
        ensure_django()
        from interface.django.serializers import DocumentSerializer

        view = DocumentView(
            document_id="8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
            name="Guidebook",
            mime_type="application/pdf",
            chunk_count=3,
            status="indexed",
            failure=None,
            created_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
            updated_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
        )

        data = DocumentSerializer(view).data

        assert data["document_id"] == view.document_id
        assert data["chunk_count"] == 3
        assert data["status"] == "indexed"
        assert data["failure"] is None
        assert set(data) == {
            "document_id",
            "name",
            "mime_type",
            "chunk_count",
            "status",
            "failure",
            "created_at",
            "updated_at",
        }

    def test_a_failure_is_its_identity_and_details_without_a_message(self) -> None:
        ensure_django()
        from interface.django.serializers import DocumentSerializer

        view = DocumentView(
            document_id="8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
            name="Guidebook",
            mime_type="application/pdf",
            chunk_count=0,
            status="failed",
            failure=FailureView(code="EmptyDocumentError", details={"min_chars": 200}),
            created_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
            updated_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
        )

        data = DocumentSerializer(view).data

        assert data["failure"] == {"code": "EmptyDocumentError", "details": {"min_chars": 200}}


class TestSearchResponseSerializer:
    def test_a_result_s_hits_are_wrapped_under_the_chunks_key(self) -> None:
        ensure_django()
        from interface.django.serializers import SearchResponseSerializer

        result = SearchResult(
            hits=[SearchHitView(chunk_id="c1", text="Check-in at 15:00", page=2, score=0.71)]
        )

        data = SearchResponseSerializer(result).data

        assert data["chunks"][0]["score"] == 0.71


class TestSearchRequestSerializer:
    def test_a_query_that_is_not_a_string_is_refused_rather_than_coerced(self) -> None:
        # What Pydantic refuses by default and a plain DRF `CharField` would stringify.
        ensure_django()
        from interface.django.serializers import SearchRequestSerializer

        serializer = SearchRequestSerializer(data={"query": 15})

        assert not serializer.is_valid()
        assert "query" in serializer.errors
