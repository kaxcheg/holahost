"""Unit tests for the Django views, with every dependency of theirs replaced by a fake — no
real DB, model, or JWT involved. The cases `tests/unit/interface/fastapi/test_router.py`
holds the FastAPI routes to, and the few that are DRF's own to get wrong.

Nothing of `interface.django` is imported at the top of this module: its views import
Django REST Framework, which reads Django's settings as it loads. `build_views_app` sets
Django up first; the dependencies are then replaced by dotted path.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import pytest
from holahost_auth import TokenContext
from holahost_http.testing import AsgiClient
from tests._support.builders import make_document, make_embedding
from tests._support.django import build_views_app
from tests._support.fakes import (
    FakeDocumentSources,
    FakeDocumentsRepo,
    FakeEmbeddingModel,
    FakeIndexingQueue,
    FakeOwnerScope,
    FakeUnitOfWork,
    FakeVectorSearch,
)

from domain.value_objects.document_status import DocumentStatus

# The subject of `make_document()`'s default owner and of `FakeVectorSearch`'s ("user-123"),
# so tests that pass no owner still resolve against the caller the views scope to.
_TOKEN = TokenContext(subject="user-123", client_id="cli-1", roles=(), act=None)
_HEADERS = {"X-Request-ID": "test-request-id"}
_DEPENDENCIES = "interface.django.dependencies"
_ABSENT = "/api/rag-documents/documents/8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b"


class _Fakes:
    """What a view's dependencies hand it, replaceable per test before the request is sent."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = FakeDocumentsRepo()
        self.vector_search = FakeVectorSearch()
        self.queue = FakeIndexingQueue()
        self.queue_scopes: list[dict[str, Any]] = []
        self.uows: list[FakeUnitOfWork] = []
        # One read without a lock per transaction, unless a test runs a use case that
        # accepts more (`FakeUnitOfWork`).
        self.unlocked_reads = 1

        def get_indexing_queue(scope: dict[str, Any]) -> FakeIndexingQueue:
            self.queue_scopes.append(scope)
            return self.queue

        def get_uow() -> FakeUnitOfWork:
            self.uows.append(FakeUnitOfWork(unlocked_reads=self.unlocked_reads))
            return self.uows[-1]

        monkeypatch.setattr(f"{_DEPENDENCIES}.get_uow", get_uow)
        monkeypatch.setattr(f"{_DEPENDENCIES}.get_owner_scope", lambda uow: FakeOwnerScope())
        monkeypatch.setattr(f"{_DEPENDENCIES}.get_documents_repo", lambda: self.repo)
        monkeypatch.setattr(f"{_DEPENDENCIES}.get_document_sources", lambda: FakeDocumentSources())
        monkeypatch.setattr(f"{_DEPENDENCIES}.get_vector_search", lambda: self.vector_search)
        monkeypatch.setattr(f"{_DEPENDENCIES}.get_indexing_queue", get_indexing_queue)
        monkeypatch.setattr(
            f"{_DEPENDENCIES}.get_embedding_model", lambda: FakeEmbeddingModel(make_embedding())
        )
        monkeypatch.setattr(
            f"{_DEPENDENCIES}.get_settings",
            lambda: SimpleNamespace(
                search_top_k=5, similarity_threshold=0.3, max_query_length=4000
            ),
        )


@pytest.fixture
def client() -> AsgiClient:
    return AsgiClient(build_views_app(_TOKEN), raise_app_exceptions=False)


@pytest.fixture
def fakes(client: AsgiClient, monkeypatch: pytest.MonkeyPatch) -> _Fakes:
    # After `client`: the module can only be imported once Django is set up.
    del client
    return _Fakes(monkeypatch)


class TestCreateDocument:
    def test_an_accepted_upload_answers_202_pending(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        response = client.post(
            "/api/rag-documents/documents",
            files={"file": ("guide.txt", b"hello world, this is guidance content", "text/plain")},
            data={"name": "Guidebook"},
            headers=_HEADERS,
        )

        assert response.status_code == 202
        body = response.json()
        assert body["name"] == "Guidebook"
        assert set(body) == {
            "document_id",
            "name",
            "mime_type",
            "chunk_count",
            "status",
            "failure",
            "created_at",
            "updated_at",
        }
        assert (body["status"], body["failure"], body["chunk_count"]) == ("pending", None, 0)
        assert [document.owner.value for document in fakes.repo.added] == ["user-123"]
        assert [str(task[0]) for task in fakes.queue.tasks] == [body["document_id"]]

    def test_the_queue_is_built_for_this_request(self, client: AsgiClient, fakes: _Fakes) -> None:
        # From the request's scope, where the edge left the id its task carries along.
        client.post(
            "/api/rag-documents/documents",
            files={"file": ("guide.txt", b"hello world", "text/plain")},
            data={"name": "Guidebook"},
            headers=_HEADERS,
        )

        (scope,) = fakes.queue_scopes
        assert scope["state"]["request_id"] == "test-request-id"

    def test_an_unreachable_queue_answers_503(self, client: AsgiClient, fakes: _Fakes) -> None:
        fakes.queue.unavailable = True

        response = client.post(
            "/api/rag-documents/documents",
            files={"file": ("guide.txt", b"hello world", "text/plain")},
            data={"name": "Guidebook"},
            headers=_HEADERS,
        )

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "IndexingUnavailableError"

    def test_the_use_case_and_the_owner_scope_share_one_unit_of_work(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        # FastAPI's dependency graph makes this so by itself; a view has to: one `get_uow()`
        # per request, handed to the use case and to the owner scope built for it.
        client.post(
            "/api/rag-documents/documents",
            files={"file": ("guide.txt", b"hello world", "text/plain")},
            data={"name": "Guidebook"},
            headers=_HEADERS,
        )

        assert len(fakes.uows) == 1

    def test_missing_name_field_returns_422(self, client: AsgiClient, fakes: _Fakes) -> None:
        response = client.post(
            "/api/rag-documents/documents",
            files={"file": ("guide.txt", b"hello world", "text/plain")},
            headers=_HEADERS,
        )

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "InvalidPayloadError"
        assert response.json()["error"]["details"]["field"] == "name"

    def test_a_body_that_is_not_a_form_is_refused_for_its_missing_file(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        response = client.post(
            "/api/rag-documents/documents", json={"name": "Guidebook"}, headers=_HEADERS
        )

        assert response.status_code == 422
        assert response.json()["error"]["details"]["field"] == "file"


class TestGetDocument:
    def test_happy_path_returns_200(self, client: AsgiClient, fakes: _Fakes) -> None:
        document = make_document()  # default owner "user-123", matching _TOKEN.subject
        fakes.repo = FakeDocumentsRepo(documents=[document])

        response = client.get(f"/api/rag-documents/documents/{document.id}", headers=_HEADERS)

        assert response.status_code == 200
        assert response.json()["document_id"] == str(document.id)

    def test_a_malformed_id_is_a_refused_field_not_a_missing_route(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        response = client.get("/api/rag-documents/documents/not-a-uuid", headers=_HEADERS)

        assert response.status_code == 422
        assert response.json()["error"]["details"] == {"field": "document_id", "limit": None}


class TestDeleteDocument:
    def test_not_found_returns_404(self, client: AsgiClient, fakes: _Fakes) -> None:
        response = client.delete(_ABSENT, headers=_HEADERS)

        assert response.status_code == 404

    def test_a_deleted_document_answers_204_with_no_body(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        document = make_document()
        fakes.repo = FakeDocumentsRepo(documents=[document])

        response = client.delete(f"/api/rag-documents/documents/{document.id}", headers=_HEADERS)

        assert response.status_code == 204
        assert response.content == b""
        assert fakes.repo.deleted == [document.id]


class TestReplaceDocument:
    def test_an_accepted_replacement_answers_202_pending(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        document = make_document(chunk_count=4)
        fakes.repo = FakeDocumentsRepo(documents=[document])

        response = client.put(
            f"/api/rag-documents/documents/{document.id}",
            files={"file": ("guide.txt", b"hello world", "text/plain")},
            headers=_HEADERS,
        )

        assert response.status_code == 202
        assert (response.json()["status"], response.json()["chunk_count"]) == ("pending", 4)
        assert [task[1] for task in fakes.queue.tasks] == [2]

    def test_not_found_returns_404(self, client: AsgiClient, fakes: _Fakes) -> None:
        response = client.put(
            _ABSENT, files={"file": ("guide.txt", b"hello world", "text/plain")}, headers=_HEADERS
        )

        assert response.status_code == 404


class TestSearchDocument:
    def test_an_absent_document_returns_404(self, client: AsgiClient, fakes: _Fakes) -> None:
        response = client.post(f"{_ABSENT}/search", json={"query": "check-in"}, headers=_HEADERS)

        assert response.status_code == 404

    def test_a_found_document_answers_its_chunks(self, client: AsgiClient, fakes: _Fakes) -> None:
        document = make_document()
        fakes.repo = FakeDocumentsRepo(documents=[document])
        fakes.unlocked_reads = 2  # the ownership check and the vector query, accepted

        response = client.post(
            f"/api/rag-documents/documents/{document.id}/search",
            json={"query": "check-in"},
            headers=_HEADERS,
        )

        assert response.status_code == 200
        assert response.json() == {"chunks": []}
        # The knobs reach the use case from the settings provider and nowhere else.
        assert fakes.vector_search.calls == [(document.id, 5, 0.3)]

    def test_a_document_nothing_of_which_was_indexed_answers_409(
        self, client: AsgiClient, fakes: _Fakes
    ) -> None:
        document = make_document(chunk_count=0, status=DocumentStatus.PENDING)
        fakes.repo = FakeDocumentsRepo(documents=[document])

        response = client.post(
            f"/api/rag-documents/documents/{document.id}/search",
            json={"query": "check-in"},
            headers=_HEADERS,
        )

        assert response.status_code == 409
        assert response.json()["error"]["details"] == {"status": "pending"}


class TestWhatAViewAnswersOnlyWhenAsked:
    """DRF answers `OPTIONS` with a description of the view and `HEAD` as a `GET` unless a
    view says otherwise. The published contract lists neither."""

    @pytest.mark.parametrize("method", ["OPTIONS", "HEAD", "PATCH"])
    def test_a_method_the_contract_does_not_list_is_405(
        self, client: AsgiClient, fakes: _Fakes, method: str
    ) -> None:
        response = client.request(method, _ABSENT, headers=_HEADERS)

        assert response.status_code == 405
        assert response.headers["Allow"] == "GET, PUT, DELETE"


class TestAViewTheEdgeDidNotAuthenticate:
    def test_is_a_service_defect_not_a_401(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # No caller in the scope. The real edge never lets such a request through, so a
        # view reached without one is a route the edge does not cover.
        client = AsgiClient(build_views_app(None), raise_app_exceptions=False)
        _Fakes(monkeypatch)

        response = client.get(_ABSENT, headers=_HEADERS)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "InternalError"


class TestReadUpload:
    """Ingest holds the whole upload in memory, so the view must not keep two copies of it
    — see `_read_upload`."""

    @staticmethod
    def _upload(content: bytes) -> Any:
        from django.core.files.uploadedfile import InMemoryUploadedFile

        return InMemoryUploadedFile(
            io.BytesIO(content), "file", "guide.txt", "text/plain", len(content), None
        )

    def test_returns_the_bytes_and_releases_the_parsers_copy(self, client: AsgiClient) -> None:
        from interface.django.views import _read_upload

        upload = self._upload(b"guidebook bytes")

        assert _read_upload(upload) == b"guidebook bytes"
        assert upload.closed

    def test_the_frameworks_own_second_close_is_harmless(self, client: AsgiClient) -> None:
        # Django closes a request's files again when the request ends; that must stay a
        # no-op rather than an error raised after the response was already produced.
        from interface.django.views import _read_upload

        upload = self._upload(b"x")

        _read_upload(upload)
        upload.close()

        assert upload.closed
