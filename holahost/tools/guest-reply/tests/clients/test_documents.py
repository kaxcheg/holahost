"""`rag-documents`: one call per operation, the file sent as is."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from pytest_httpserver import HTTPServer

from guest_reply.clients.documents import (
    API_BASE,
    READ_TIMEOUT,
    Document,
    DocumentsClient,
    UploadFailure,
)
from guest_reply.errors import GuestReplyError, RequestRejectedError, UnexpectedResponseError
from tests._support import (
    ACCEPTED,
    DOCUMENT,
    DOCUMENT_ID,
    DOCUMENTS,
    SEARCH,
    accepted,
    caller,
    calls,
    capture_upload,
    document,
    failed,
    hits,
)


def _client(httpserver: HTTPServer, http: httpx.Client) -> DocumentsClient:
    return DocumentsClient(caller(httpserver, http, API_BASE))


def test_create_sends_the_file_and_the_name(httpserver: HTTPServer, http: httpx.Client) -> None:
    seen: list[dict[str, Any]] = []
    httpserver.expect_request(DOCUMENTS, method="POST").respond_with_handler(
        capture_upload(accepted(), ACCEPTED, seen)
    )
    result = _client(httpserver, http).create(b"# Villa", filename="guidebook.md", name="Villa")
    assert result == Document(
        document_id=DOCUMENT_ID, chunk_count=0, status="pending", failure=None
    )
    assert seen == [{"form": {"name": "Villa"}, "files": {"file": ("guidebook.md", b"# Villa")}}]


def test_replace_is_one_put_that_keeps_the_name_unless_given(
    httpserver: HTTPServer, http: httpx.Client
) -> None:
    seen: list[dict[str, Any]] = []
    httpserver.expect_request(DOCUMENT, method="PUT").respond_with_handler(
        capture_upload(accepted(5), ACCEPTED, seen)
    )
    result = _client(httpserver, http).replace(DOCUMENT_ID, b"v2", filename="g.md", name=None)
    # Until the new content is indexed, the previous one is what a search serves.
    assert (result.status, result.chunk_count) == ("pending", 5)
    assert seen[0]["form"] == {}
    assert calls(httpserver) == [("PUT", DOCUMENT)]


def test_replace_sends_a_new_name(httpserver: HTTPServer, http: httpx.Client) -> None:
    seen: list[dict[str, Any]] = []
    httpserver.expect_request(DOCUMENT, method="PUT").respond_with_handler(
        capture_upload(accepted(), ACCEPTED, seen)
    )
    _client(httpserver, http).replace(DOCUMENT_ID, b"v2", filename="g.md", name="New")
    assert seen[0]["form"] == {"name": "New"}


def test_get_is_one_read_of_the_status(httpserver: HTTPServer, http: httpx.Client) -> None:
    httpserver.expect_request(DOCUMENT, method="GET").respond_with_json(document(chunk_count=7))
    result = _client(httpserver, http).get(DOCUMENT_ID)
    assert result == Document(
        document_id=DOCUMENT_ID, chunk_count=7, status="indexed", failure=None
    )
    assert calls(httpserver) == [("GET", DOCUMENT)]


def test_a_failed_upload_carries_the_services_code_and_details(
    httpserver: HTTPServer, http: httpx.Client
) -> None:
    body = failed("TooManyChunksError", {"limit": 2000, "actual": 2400})
    httpserver.expect_request(DOCUMENT, method="GET").respond_with_json(body)
    result = _client(httpserver, http).get(DOCUMENT_ID)
    assert result.status == "failed"
    assert result.failure == UploadFailure(
        code="TooManyChunksError", details={"limit": 2000, "actual": 2400}
    )


@pytest.mark.parametrize(
    "body",
    [
        document("failed"),  # failed, and no reason why
        document("indexed", failure={"code": "InternalError", "details": {}}),
        document("archived"),  # a status outside the contract
    ],
    ids=["failed-without-failure", "failure-without-failed", "unknown-status"],
)
def test_a_status_and_a_failure_that_disagree_are_outside_the_contract(
    httpserver: HTTPServer, http: httpx.Client, body: dict[str, Any]
) -> None:
    httpserver.expect_request(DOCUMENT, method="GET").respond_with_json(body)
    with pytest.raises(UnexpectedResponseError):
        _client(httpserver, http).get(DOCUMENT_ID)


_FILES_FAULT: list[tuple[str, dict[str, object]]] = [
    ("DocumentParseError", {}),
    ("EmptyDocumentError", {"min_chars": 1}),
    ("ParsedTextTooLargeError", {"limit": 2_000_000, "actual": 2_500_000}),
    ("TooManyChunksError", {"limit": 2000, "actual": 2400}),
    ("IndexingTimedOutError", {"limit_seconds": 300}),
]
_SERVICES_FAULT: list[tuple[str, dict[str, object]]] = [
    ("IndexingAttemptsExhaustedError", {"attempts": 3}),
    ("InternalError", {}),
]


class TestUploadFailureAsAnError:
    @pytest.mark.parametrize(("code", "details"), _FILES_FAULT, ids=[c for c, _ in _FILES_FAULT])
    def test_the_files_fault_is_a_refusal_of_the_request(
        self, code: str, details: dict[str, object]
    ) -> None:
        self._check(UploadFailure(code=code, details=details), RequestRejectedError)

    @pytest.mark.parametrize(
        ("code", "details"), _SERVICES_FAULT, ids=[c for c, _ in _SERVICES_FAULT]
    )
    def test_the_services_fault_is_an_answer_outside_its_contract(
        self, code: str, details: dict[str, object]
    ) -> None:
        self._check(UploadFailure(code=code, details=details), UnexpectedResponseError)

    @staticmethod
    def _check(failure: UploadFailure, kind: type[GuestReplyError]) -> None:
        error = failure.error()
        assert type(error) is kind
        # The service's code is not renamed, and its details are what the operator acts on.
        assert (error.code, error.details) == (failure.code, failure.details)
        assert error.message


def test_search_sends_the_message_and_reads_the_chunks_in_order(
    httpserver: HTTPServer, http: httpx.Client
) -> None:
    httpserver.expect_request(SEARCH, method="POST", json={"query": "check-in?"}).respond_with_json(
        hits("Check-in 15:00", "Parking")
    )
    chunks = _client(httpserver, http).search(DOCUMENT_ID, "check-in?")
    assert [chunk.text for chunk in chunks] == ["Check-in 15:00", "Parking"]


def test_an_empty_search_is_an_empty_list(httpserver: HTTPServer, http: httpx.Client) -> None:
    httpserver.expect_request(SEARCH, method="POST").respond_with_json(hits())
    assert _client(httpserver, http).search(DOCUMENT_ID, "anything") == []


def test_delete_is_one_delete(httpserver: HTTPServer, http: httpx.Client) -> None:
    httpserver.expect_request(DOCUMENT, method="DELETE").respond_with_data("", status=204)
    _client(httpserver, http).delete(DOCUMENT_ID)
    assert calls(httpserver) == [("DELETE", DOCUMENT)]


def test_no_call_waits_longer_than_the_documents_read_timeout(
    httpserver: HTTPServer, http: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The upload no longer waits for the indexing: every call here is answered within seconds.
    seen: list[float | None] = []
    send = http.request

    def spy(*args: Any, **kwargs: Any) -> httpx.Response:
        seen.append(kwargs["timeout"].read)
        return send(*args, **kwargs)

    monkeypatch.setattr(http, "request", spy)
    httpserver.expect_request(DOCUMENTS, method="POST").respond_with_json(accepted(), status=202)
    httpserver.expect_request(DOCUMENT, method="PUT").respond_with_json(accepted(), status=202)
    httpserver.expect_request(DOCUMENT, method="GET").respond_with_json(document())
    httpserver.expect_request(SEARCH, method="POST").respond_with_json(hits())
    httpserver.expect_request(DOCUMENT, method="DELETE").respond_with_data("", status=204)
    client = _client(httpserver, http)
    client.create(b"x", filename="g.md", name="g")
    client.replace(DOCUMENT_ID, b"x", filename="g.md", name=None)
    client.get(DOCUMENT_ID)
    client.search(DOCUMENT_ID, "q")
    client.delete(DOCUMENT_ID)
    assert seen == [READ_TIMEOUT] * 5
    assert READ_TIMEOUT == 10.0
