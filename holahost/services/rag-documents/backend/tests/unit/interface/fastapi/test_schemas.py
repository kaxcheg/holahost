"""Unit tests for interface-layer Pydantic schemas."""

from datetime import UTC, datetime

from application.dto.documents import DocumentView, FailureView
from application.dto.search import SearchHitView, SearchResult
from domain.value_objects.document_status import DocumentStatus
from interface.fastapi.schemas import DocumentResponse, HealthResponse, SearchResponse


def _view(*, status: str = "indexed", failure: FailureView | None = None) -> DocumentView:
    return DocumentView(
        document_id="8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
        name="Guidebook",
        mime_type="application/pdf",
        chunk_count=3,
        status=status,
        failure=failure,
        created_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
        updated_at=datetime(2026, 8, 4, 10, 15, 30, tzinfo=UTC),
    )


class TestDocumentResponse:
    def test_publishes_every_status_the_domain_has(self) -> None:
        # The field names the domain's members, so a renamed one fails the type check; a
        # member added to the domain and not here would be answered as a 500 by response
        # validation. A new status is a contract change: this, then `openapi.json`.
        published = DocumentResponse.model_json_schema()["properties"]["status"]["enum"]

        assert published == [status.value for status in DocumentStatus]

    def test_from_view_round_trips_all_fields(self) -> None:
        view = _view()

        response = DocumentResponse.from_view(view)

        assert response.document_id == view.document_id
        assert response.chunk_count == 3
        assert response.status == "indexed"
        assert response.failure is None

    def test_a_failure_is_its_identity_and_details_without_a_message(self) -> None:
        view = _view(
            status="failed",
            failure=FailureView(code="TooManyChunksError", details={"limit": 500, "actual": 712}),
        )

        dumped = DocumentResponse.from_view(view).model_dump(mode="json")

        assert dumped["status"] == "failed"
        assert dumped["failure"] == {
            "code": "TooManyChunksError",
            "details": {"limit": 500, "actual": 712},
        }

    def test_an_unforeseen_failure_is_published_as_internal(self) -> None:
        view = _view(status="failed", failure=FailureView(code="InternalError", details={}))

        dumped = DocumentResponse.from_view(view).model_dump(mode="json")

        assert dumped["failure"] == {"code": "InternalError", "details": {}}


class TestSearchResponse:
    def test_from_result_wraps_hits_under_chunks_key(self) -> None:
        result = SearchResult(
            hits=[SearchHitView(chunk_id="c1", text="Check-in at 15:00", page=2, score=0.71)]
        )

        response = SearchResponse.from_result(result)

        assert response.model_dump()["chunks"][0]["score"] == 0.71


class TestHealthResponse:
    def test_status_field(self) -> None:
        assert HealthResponse(status="ok").status == "ok"
