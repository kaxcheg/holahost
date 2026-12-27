"""The scenarios, by the calls they make: HTTP is faked, the order is what is checked."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytest_httpserver import HTTPServer

from guest_reply import flows
from guest_reply.clients.documents import Document
from guest_reply.clients.generation import Usage
from guest_reply.errors import (
    DocumentNotFoundError,
    FileUnreadableError,
    IndexingNotFinishedError,
    ProviderUnavailableError,
    RequestRejectedError,
    ServiceUnreachableError,
    UnexpectedResponseError,
)
from tests._support import (
    ACCEPTED,
    DOCUMENT,
    DOCUMENT_ID,
    DOCUMENTS,
    GENERATE,
    SEARCH,
    FakeTime,
    accepted,
    calls,
    capture_upload,
    document,
    envelope,
    failed,
    generated,
    hits,
    services,
)

_ANSWER = flows.Answer(
    text="Check-in is from 15:00.",
    chunks_used=1,
    usage=Usage(input_tokens=120, output_tokens=12),
    provider="anthropic",
    model="claude-haiku-4-5",
)

_INDEXED = Document(document_id=DOCUMENT_ID, chunk_count=3, status="indexed", failure=None)


@pytest.fixture
def svc(httpserver: HTTPServer, http: httpx.Client) -> flows.Services:
    return services(httpserver, http)


@pytest.fixture
def guidebook(tmp_path: Path) -> Path:
    path = tmp_path / "guidebook.md"
    path.write_text("# Villa\nCheck-in from 15:00.\n", encoding="utf-8")
    return path


def _expect(httpserver: HTTPServer, method: str, path: str, body: Any, status: int = 200) -> None:
    httpserver.expect_ordered_request(path, method=method).respond_with_json(body, status=status)


def _expect_deleted(httpserver: HTTPServer) -> None:
    httpserver.expect_ordered_request(DOCUMENT, method="DELETE").respond_with_data("", status=204)


def _expect_created(httpserver: HTTPServer) -> None:
    _expect(httpserver, "POST", DOCUMENTS, accepted(), status=ACCEPTED)


def _expect_indexed(httpserver: HTTPServer) -> None:
    """The upload accepted, and indexed by the first read."""
    _expect_created(httpserver)
    _expect(httpserver, "GET", DOCUMENT, document())


def _never_indexed(httpserver: HTTPServer) -> None:
    """Every read from here on finds the upload still pending."""
    httpserver.expect_request(DOCUMENT, method="GET").respond_with_json(accepted())


class TestWaitUntilIndexed:
    def test_a_final_status_on_the_first_read_is_no_pause(
        self, svc: flows.Services, httpserver: HTTPServer, fake_time: FakeTime
    ) -> None:
        _expect(httpserver, "GET", DOCUMENT, document())
        assert flows.wait_until_indexed(svc, DOCUMENT_ID) == _INDEXED
        assert (calls(httpserver), fake_time.pauses) == ([("GET", DOCUMENT)], [])

    def test_the_pause_doubles_from_one_second_up_to_ten(
        self, svc: flows.Services, httpserver: HTTPServer, fake_time: FakeTime
    ) -> None:
        for _ in range(6):
            _expect(httpserver, "GET", DOCUMENT, accepted())
        _expect(httpserver, "GET", DOCUMENT, document())
        assert flows.wait_until_indexed(svc, DOCUMENT_ID) == _INDEXED
        assert fake_time.pauses == [1, 2, 4, 8, 10, 10]
        assert calls(httpserver) == [("GET", DOCUMENT)] * 7

    def test_a_failed_upload_is_returned_for_the_caller_to_judge(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        # What a failure calls for is the scenario's: ingest deletes, replace leaves it alone.
        _expect(httpserver, "GET", DOCUMENT, failed("EmptyDocumentError", {"min_chars": 1}))
        result = flows.wait_until_indexed(svc, DOCUMENT_ID)
        assert result.status == "failed"
        assert result.failure is not None
        assert result.failure.code == "EmptyDocumentError"

    def test_it_gives_up_rather_than_wait_past_the_longest_wait(
        self, svc: flows.Services, httpserver: HTTPServer, fake_time: FakeTime
    ) -> None:
        _never_indexed(httpserver)
        with pytest.raises(IndexingNotFinishedError) as error:
            flows.wait_until_indexed(svc, DOCUMENT_ID)
        waited = sum(fake_time.pauses)
        assert waited <= flows.INDEXING_WAIT_MAX < waited + 10
        assert fake_time.pauses[:6] == [1, 2, 4, 8, 10, 10]
        assert len(httpserver.log) == len(fake_time.pauses) + 1
        # The operator is told which document: it is left as it is, and may yet be indexed.
        assert error.value.code == "IndexingNotFinishedError"
        assert error.value.details == {"document_id": DOCUMENT_ID}
        assert DOCUMENT_ID in error.value.message
        # The same reaction as a service that did not answer in time.
        assert isinstance(error.value, ServiceUnreachableError)

    def test_the_longest_wait_is_a_quarter_of_an_hour(self) -> None:
        assert flows.INDEXING_WAIT_MAX == 15 * 60

    def test_a_read_that_fails_ends_the_wait(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        _expect(httpserver, "GET", DOCUMENT, envelope("NotFoundError"), status=404)
        with pytest.raises(DocumentNotFoundError):
            flows.wait_until_indexed(svc, DOCUMENT_ID)
        assert calls(httpserver) == [("GET", DOCUMENT)]


class TestIngest:
    def test_one_create_then_reads_until_indexed(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        seen: list[dict[str, Any]] = []
        httpserver.expect_ordered_request(DOCUMENTS, method="POST").respond_with_handler(
            capture_upload(accepted(), ACCEPTED, seen)
        )
        _expect(httpserver, "GET", DOCUMENT, accepted())
        _expect(httpserver, "GET", DOCUMENT, document())
        assert flows.ingest(svc, guidebook, name=None) == _INDEXED
        assert calls(httpserver) == [("POST", DOCUMENTS), ("GET", DOCUMENT), ("GET", DOCUMENT)]
        assert seen[0]["form"] == {"name": "guidebook.md"}
        assert seen[0]["files"] == {"file": ("guidebook.md", guidebook.read_bytes())}

    def test_a_name_replaces_the_files(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        seen: list[dict[str, Any]] = []
        httpserver.expect_ordered_request(DOCUMENTS, method="POST").respond_with_handler(
            capture_upload(accepted(), ACCEPTED, seen)
        )
        _expect(httpserver, "GET", DOCUMENT, document())
        flows.ingest(svc, guidebook, name="Villa")
        assert seen[0]["form"] == {"name": "Villa"}

    @pytest.mark.parametrize("name", ["missing.md", "."])
    def test_an_unreadable_path_makes_no_call(
        self, svc: flows.Services, httpserver: HTTPServer, tmp_path: Path, name: str
    ) -> None:
        with pytest.raises(FileUnreadableError):
            flows.ingest(svc, tmp_path / name, name=None)
        assert httpserver.log == []

    def test_a_refused_upload_is_the_only_call(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect(httpserver, "POST", DOCUMENTS, envelope("UploadTooLargeError"), status=413)
        with pytest.raises(RequestRejectedError):
            flows.ingest(svc, guidebook, name=None)
        assert calls(httpserver) == [("POST", DOCUMENTS)]

    def test_an_upload_the_service_could_not_index_is_deleted(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _expect(httpserver, "GET", DOCUMENT, failed("EmptyDocumentError", {"min_chars": 1}))
        _expect_deleted(httpserver)
        with pytest.raises(RequestRejectedError) as error:
            flows.ingest(svc, guidebook, name=None)
        assert (error.value.code, error.value.details) == ("EmptyDocumentError", {"min_chars": 1})
        assert error.value.cleanup_failure is None
        assert calls(httpserver) == [("POST", DOCUMENTS), ("GET", DOCUMENT), ("DELETE", DOCUMENT)]

    def test_an_indexing_the_service_failed_is_its_fault_not_the_files(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _expect(
            httpserver, "GET", DOCUMENT, failed("IndexingAttemptsExhaustedError", {"attempts": 3})
        )
        _expect_deleted(httpserver)
        with pytest.raises(UnexpectedResponseError) as error:
            flows.ingest(svc, guidebook, name=None)
        assert error.value.code == "IndexingAttemptsExhaustedError"
        assert calls(httpserver)[-1] == ("DELETE", DOCUMENT)

    def test_a_failed_deletion_rides_on_the_indexing_failure(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _expect(
            httpserver, "GET", DOCUMENT, failed("TooManyChunksError", {"limit": 2, "actual": 3})
        )
        _expect(httpserver, "DELETE", DOCUMENT, envelope("InternalError"), status=500)
        with pytest.raises(RequestRejectedError) as error:
            flows.ingest(svc, guidebook, name=None)
        assert error.value.code == "TooManyChunksError"
        failure = error.value.cleanup_failure
        assert failure is not None
        assert failure.document_id == DOCUMENT_ID
        assert isinstance(failure.error, UnexpectedResponseError)

    def test_a_wait_that_runs_out_leaves_the_document(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _never_indexed(httpserver)
        with pytest.raises(IndexingNotFinishedError):
            flows.ingest(svc, guidebook, name=None)
        assert ("DELETE", DOCUMENT) not in calls(httpserver)


class TestReplace:
    def test_one_put_then_the_wait(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect(httpserver, "PUT", DOCUMENT, accepted(4), status=ACCEPTED)
        _expect(httpserver, "GET", DOCUMENT, document(chunk_count=5))
        result = flows.replace(svc, DOCUMENT_ID, guidebook, name=None)
        assert (result.document_id, result.chunk_count) == (DOCUMENT_ID, 5)
        assert calls(httpserver) == [("PUT", DOCUMENT), ("GET", DOCUMENT)]

    def test_a_failed_indexing_deletes_nothing(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        # The previous content is still what a search serves.
        _expect(httpserver, "PUT", DOCUMENT, accepted(4), status=ACCEPTED)
        _expect(httpserver, "GET", DOCUMENT, failed("DocumentParseError", chunk_count=4))
        with pytest.raises(RequestRejectedError) as error:
            flows.replace(svc, DOCUMENT_ID, guidebook, name=None)
        assert error.value.code == "DocumentParseError"
        assert error.value.cleanup_failure is None
        assert calls(httpserver) == [("PUT", DOCUMENT), ("GET", DOCUMENT)]

    def test_a_wait_that_runs_out_deletes_nothing(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect(httpserver, "PUT", DOCUMENT, accepted(4), status=ACCEPTED)
        _never_indexed(httpserver)
        with pytest.raises(IndexingNotFinishedError):
            flows.replace(svc, DOCUMENT_ID, guidebook, name=None)
        assert ("DELETE", DOCUMENT) not in calls(httpserver)


class TestAsk:
    def test_search_then_generation(self, svc: flows.Services, httpserver: HTTPServer) -> None:
        _expect(httpserver, "POST", SEARCH, hits("Check-in from 15:00"))
        _expect(httpserver, "POST", GENERATE, generated())
        assert flows.ask(svc, DOCUMENT_ID, "When can I check in?") == _ANSWER
        assert calls(httpserver) == [("POST", SEARCH), ("POST", GENERATE)]

    def test_generation_gets_the_alias_and_the_fragments(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        _expect(httpserver, "POST", SEARCH, hits("Check-in from 15:00"))
        _expect(httpserver, "POST", GENERATE, generated())
        flows.ask(svc, DOCUMENT_ID, "When can I check in?")
        body = json.loads(httpserver.log[1][0].data)
        assert body["model"] == "fast"
        assert "Check-in from 15:00" in body["messages"][0]["content"]

    def test_an_empty_search_skips_generation(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        _expect(httpserver, "POST", SEARCH, hits())
        assert flows.ask(svc, DOCUMENT_ID, "Is there a sauna?") is None
        assert calls(httpserver) == [("POST", SEARCH)]

    def test_a_missing_document_stops_before_generation(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        _expect(httpserver, "POST", SEARCH, envelope("NotFoundError"), status=404)
        with pytest.raises(DocumentNotFoundError):
            flows.ask(svc, DOCUMENT_ID, "q")
        assert calls(httpserver) == [("POST", SEARCH)]

    def test_a_document_not_indexed_stops_before_generation(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        body = envelope("DocumentNotReadyError", "not ready", {"status": "pending"})
        _expect(httpserver, "POST", SEARCH, body, status=409)
        with pytest.raises(RequestRejectedError) as error:
            flows.ask(svc, DOCUMENT_ID, "q")
        assert error.value.message == "the document is not indexed yet"
        assert calls(httpserver) == [("POST", SEARCH)]


class TestOneShot:
    def test_create_wait_ask_delete(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _expect(httpserver, "GET", DOCUMENT, accepted())
        _expect(httpserver, "GET", DOCUMENT, document())
        _expect(httpserver, "POST", SEARCH, hits("Check-in from 15:00"))
        _expect(httpserver, "POST", GENERATE, generated())
        _expect_deleted(httpserver)
        shot = flows.ask_from_file(svc, guidebook, "When can I check in?")
        assert shot == flows.OneShot(document_id=DOCUMENT_ID, answer=_ANSWER, cleanup_failure=None)
        assert calls(httpserver) == [
            ("POST", DOCUMENTS),
            ("GET", DOCUMENT),
            ("GET", DOCUMENT),
            ("POST", SEARCH),
            ("POST", GENERATE),
            ("DELETE", DOCUMENT),
        ]

    def test_the_document_is_deleted_when_generation_fails(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits("x"))
        _expect(httpserver, "POST", GENERATE, envelope("UpstreamLlmError"), status=502)
        _expect_deleted(httpserver)
        with pytest.raises(ProviderUnavailableError) as error:
            flows.ask_from_file(svc, guidebook, "q")
        assert error.value.cleanup_failure is None
        assert calls(httpserver)[-1] == ("DELETE", DOCUMENT)

    def test_a_failed_deletion_rides_on_the_original_error(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits("x"))
        _expect(httpserver, "POST", GENERATE, envelope("UpstreamLlmError"), status=502)
        _expect(httpserver, "DELETE", DOCUMENT, envelope("InternalError"), status=500)
        with pytest.raises(ProviderUnavailableError) as error:
            flows.ask_from_file(svc, guidebook, "q")
        failure = error.value.cleanup_failure
        assert failure is not None
        assert failure.document_id == DOCUMENT_ID
        assert isinstance(failure.error, UnexpectedResponseError)

    def test_a_failed_deletion_after_an_answer_comes_back_beside_it(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits("Check-in from 15:00"))
        _expect(httpserver, "POST", GENERATE, generated())
        _expect(httpserver, "DELETE", DOCUMENT, envelope("InternalError"), status=500)
        shot = flows.ask_from_file(svc, guidebook, "q")
        assert shot.answer == _ANSWER
        assert shot.cleanup_failure is not None
        assert shot.cleanup_failure.error.code == "InternalError"

    def test_a_document_already_gone_is_no_cleanup_failure(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits("Check-in from 15:00"))
        _expect(httpserver, "POST", GENERATE, generated())
        _expect(httpserver, "DELETE", DOCUMENT, envelope("NotFoundError"), status=404)
        shot = flows.ask_from_file(svc, guidebook, "q")
        assert (shot.answer, shot.cleanup_failure) == (_ANSWER, None)

    def test_no_context_still_deletes(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits())
        _expect_deleted(httpserver)
        assert flows.ask_from_file(svc, guidebook, "q").answer is None
        assert calls(httpserver)[-2:] == [("POST", SEARCH), ("DELETE", DOCUMENT)]

    def test_a_refused_upload_stops_everything(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        # The service accepted nothing: there is nothing to wait for, and nothing to delete.
        _expect(httpserver, "POST", DOCUMENTS, envelope("UnsupportedMediaTypeError"), status=415)
        with pytest.raises(RequestRejectedError):
            flows.ask_from_file(svc, guidebook, "q")
        assert calls(httpserver) == [("POST", DOCUMENTS)]

    def test_an_unreadable_file_makes_no_call(
        self, svc: flows.Services, httpserver: HTTPServer, tmp_path: Path
    ) -> None:
        with pytest.raises(FileUnreadableError):
            flows.ask_from_file(svc, tmp_path / "missing.md", "q")
        assert httpserver.log == []

    def test_a_failed_indexing_skips_the_ask_and_deletes_once(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _expect(httpserver, "GET", DOCUMENT, failed("DocumentParseError"))
        _expect_deleted(httpserver)
        with pytest.raises(RequestRejectedError) as error:
            flows.ask_from_file(svc, guidebook, "q")
        assert error.value.code == "DocumentParseError"
        assert error.value.cleanup_failure is None
        assert calls(httpserver) == [("POST", DOCUMENTS), ("GET", DOCUMENT), ("DELETE", DOCUMENT)]

    def test_a_wait_that_runs_out_still_deletes(
        self, svc: flows.Services, httpserver: HTTPServer, guidebook: Path
    ) -> None:
        _expect_created(httpserver)
        _never_indexed(httpserver)
        httpserver.expect_request(DOCUMENT, method="DELETE").respond_with_data("", status=204)
        with pytest.raises(IndexingNotFinishedError) as error:
            flows.ask_from_file(svc, guidebook, "q")
        assert error.value.cleanup_failure is None
        made = calls(httpserver)
        assert made[-1] == ("DELETE", DOCUMENT)
        assert ("POST", SEARCH) not in made

    def test_a_defect_still_deletes_the_document(
        self,
        svc: flows.Services,
        httpserver: HTTPServer,
        guidebook: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def broken(*_args: object) -> None:
            raise RuntimeError("defect")

        monkeypatch.setattr(flows, "render", broken)
        _expect_indexed(httpserver)
        _expect(httpserver, "POST", SEARCH, hits("x"))
        _expect_deleted(httpserver)
        with pytest.raises(RuntimeError):
            flows.ask_from_file(svc, guidebook, "q")
        assert calls(httpserver)[-1] == ("DELETE", DOCUMENT)


class TestRemove:
    def test_one_delete(self, svc: flows.Services, httpserver: HTTPServer) -> None:
        _expect_deleted(httpserver)
        flows.remove(svc, DOCUMENT_ID)
        assert calls(httpserver) == [("DELETE", DOCUMENT)]

    def test_a_missing_document_is_not_found(
        self, svc: flows.Services, httpserver: HTTPServer
    ) -> None:
        _expect(httpserver, "DELETE", DOCUMENT, envelope("NotFoundError"), status=404)
        with pytest.raises(DocumentNotFoundError):
            flows.remove(svc, DOCUMENT_ID)
