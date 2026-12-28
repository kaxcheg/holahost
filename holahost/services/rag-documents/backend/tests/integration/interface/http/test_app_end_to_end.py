"""End-to-end: an upload accepted, indexed by the worker's task, searched, replaced and
deleted, through the real application on each stack, real Postgres and real JWT validation.
Proves the composition root actually wires (fakes in test_router.py can't catch a real
wiring bug).

The queue is the double `indexing` (`conftest.py`): it holds what the application
published, and `drain()` runs it with the worker's own task function — what a worker does,
without a broker. A real broker is in `tests/integration/scripts/`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from holahost_http.testing import AsgiClient
from sqlalchemy import create_engine, text
from tests._support.worker import DrainedQueue, completion_events

pytestmark = pytest.mark.integration

_DOCUMENTS = "/api/rag-documents/documents"
# > MIN_EXTRACTED_TEXT_CHARS (200) — real pipeline, real check, not mocked.
_GUIDEBOOK = (
    b"Check-in is at 15:00. Check-out is at 11:00. "
    b"The wifi password is posted on the fridge. "
    b"Parking is available in the garage behind the building. "
    b"For any issues, contact the host through the platform messaging system. "
    b"Quiet hours are from 22:00 to 08:00."
)
_RULES = (
    b"# House rules\n\nCheck-in moved to 16:00 and check-out to 10:00. "
    b"The wifi password is now printed on the router in the hallway. "
    b"Parking moved to the open lot across the street, free after 18:00. "
    b"Quiet hours are unchanged: from 22:00 to 08:00, every day of the week."
)
_TOO_SHORT = b"Check-in is at 15:00."


def _create(client: AsgiClient, headers: dict[str, str], content: bytes = _GUIDEBOOK) -> str:
    response = client.post(
        _DOCUMENTS,
        files={"file": ("guide.txt", content, "text/plain")},
        data={"name": "Guidebook"},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    document_id: str = response.json()["document_id"]
    return document_id


def _rows(superuser_dsn: str, sql: str, **params: object) -> list[tuple[Any, ...]]:
    """The table's word, as the superuser — past row-level security and past the adapters."""
    engine = create_engine(superuser_dsn)
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(sql), params)]
    finally:
        engine.dispose()


def _stored_files(superuser_dsn: str, document_id: str) -> list[tuple[Any, ...]]:
    return [
        (version, mime_type, bytes(content))
        for version, mime_type, content in _rows(
            superuser_dsn,
            "SELECT version, mime_type, content FROM document_sources"
            " WHERE document_id = :document_id ORDER BY version",
            document_id=document_id,
        )
    ]


def test_an_upload_is_accepted_then_indexed_then_searched(
    client: AsgiClient, auth_headers: dict[str, str], indexing: DrainedQueue
) -> None:
    created = client.post(
        _DOCUMENTS,
        files={"file": ("guide.txt", _GUIDEBOOK, "text/plain")},
        data={"name": "Guidebook"},
        headers=auth_headers,
    )
    assert created.status_code == 202, created.text
    assert (created.json()["status"], created.json()["chunk_count"]) == ("pending", 0)
    document_id = created.json()["document_id"]
    url = f"{_DOCUMENTS}/{document_id}"
    query = {"query": "what time is check-in"}

    not_yet = client.post(f"{url}/search", json=query, headers=auth_headers)
    assert not_yet.status_code == 409, not_yet.text
    assert not_yet.json()["error"]["details"] == {"status": "pending"}

    indexing.drain()

    read = client.get(url, headers=auth_headers)
    assert read.status_code == 200
    assert read.json()["status"] == "indexed"
    assert read.json()["failure"] is None
    assert read.json()["chunk_count"] >= 1

    found = client.post(f"{url}/search", json=query, headers=auth_headers)
    assert found.status_code == 200, found.text
    assert found.json()["chunks"]

    assert client.delete(url, headers=auth_headers).status_code == 204
    assert client.get(url, headers=auth_headers).status_code == 404


def test_the_files_kept_are_the_served_one_and_the_one_being_indexed(
    client: AsgiClient,
    auth_headers: dict[str, str],
    indexing: DrainedQueue,
    superuser_dsn: str,
) -> None:
    document_id = _create(client, auth_headers)
    url = f"{_DOCUMENTS}/{document_id}"
    assert _stored_files(superuser_dsn, document_id) == [(1, "text/plain", _GUIDEBOOK)]
    indexing.drain()
    served = client.get(url, headers=auth_headers).json()

    replaced = client.put(
        url, files={"file": ("rules.md", _RULES, "text/markdown")}, headers=auth_headers
    )

    # Accepted: the new file is stored beside the served one, which search still answers
    # from — the document still reads as what it serves.
    assert replaced.status_code == 202, replaced.text
    assert replaced.json()["status"] == "pending"
    assert replaced.json()["chunk_count"] == served["chunk_count"]
    assert replaced.json()["mime_type"] == "text/plain"
    assert _stored_files(superuser_dsn, document_id) == [
        (1, "text/plain", _GUIDEBOOK),
        (2, "text/markdown", _RULES),
    ]

    indexing.drain()

    # Indexed: the new content is served, and its file is the only one left.
    assert client.get(url, headers=auth_headers).json()["mime_type"] == "text/markdown"
    assert _stored_files(superuser_dsn, document_id) == [(2, "text/markdown", _RULES)]
    assert client.delete(url, headers=auth_headers).status_code == 204
    assert _stored_files(superuser_dsn, document_id) == []


def test_a_file_the_worker_refuses_ends_the_upload_failed(
    client: AsgiClient,
    auth_headers: dict[str, str],
    indexing: DrainedQueue,
    superuser_dsn: str,
) -> None:
    document_id = _create(client, auth_headers, _TOO_SHORT)
    url = f"{_DOCUMENTS}/{document_id}"

    indexing.drain()

    read = client.get(url, headers=auth_headers).json()
    assert read["status"] == "failed"
    # The identity and the `details` an error response would have carried.
    assert read["failure"] == {"code": "EmptyDocumentError", "details": {"min_chars": 200}}
    assert read["chunk_count"] == 0
    assert _stored_files(superuser_dsn, document_id) == []
    searched = client.post(f"{url}/search", json={"query": "check-in"}, headers=auth_headers)
    assert searched.status_code == 409
    assert searched.json()["error"]["details"] == {"status": "failed"}


def test_a_failed_replacement_leaves_what_search_serves(
    client: AsgiClient, auth_headers: dict[str, str], indexing: DrainedQueue
) -> None:
    document_id = _create(client, auth_headers)
    url = f"{_DOCUMENTS}/{document_id}"
    indexing.drain()
    served = client.get(url, headers=auth_headers).json()

    client.put(url, files={"file": ("short.txt", _TOO_SHORT, "text/plain")}, headers=auth_headers)
    indexing.drain()

    read = client.get(url, headers=auth_headers).json()
    assert read["status"] == "failed"
    assert read["failure"]["code"] == "EmptyDocumentError"
    assert read["chunk_count"] == served["chunk_count"]
    assert read["updated_at"] == served["updated_at"]
    found = client.post(
        f"{url}/search", json={"query": "what time is check-in"}, headers=auth_headers
    )
    assert found.status_code == 200
    assert found.json()["chunks"]


def test_a_task_of_a_deleted_document_does_nothing(
    client: AsgiClient, auth_headers: dict[str, str], indexing: DrainedQueue
) -> None:
    document_id = _create(client, auth_headers)
    assert client.delete(f"{_DOCUMENTS}/{document_id}", headers=auth_headers).status_code == 204

    with completion_events() as events:
        indexing.drain()

    assert [event["outcome"] for event in events] == ["skipped"]


def test_an_unreachable_queue_answers_503_and_stores_nothing(
    client: AsgiClient, auth_headers: dict[str, str], superuser_dsn: str
) -> None:
    # No `indexing` double: the real adapter, pointed at a broker nothing listens on.
    response = client.post(
        _DOCUMENTS,
        files={"file": ("guide.txt", _GUIDEBOOK, "text/plain")},
        data={"name": "Guidebook"},
        headers=auth_headers,
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "IndexingUnavailableError"
    assert _rows(superuser_dsn, "SELECT count(*) FROM documents") == [(0,)]
    assert _rows(superuser_dsn, "SELECT count(*) FROM document_sources") == [(0,)]


def test_health_is_public_and_ok(client: AsgiClient) -> None:
    response = client.get("/api/rag-documents/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_missing_request_id_returns_422_against_the_real_app(
    client: AsgiClient, make_token: Callable[..., str]
) -> None:
    # test_edge.py proves the rule against a stubbed stack; this proves the real app,
    # with real auth resolved, enforces it too — and enforces it *before* auth: the token
    # below is valid, so a 422 here can only have come from the request-id check.
    token = make_token(sub="user-123", client_id="cli-1")

    response = client.get(
        "/api/rag-documents/documents/8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
        headers={"Authorization": f"Bearer {token}"},  # no X-Request-ID
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "MalformedRequestError"
    # Mute: the one error answered before authentication, so it names nothing a caller
    # could use to get past the check. The cause goes to the log.
    assert body["error"]["details"] == {}
    assert "X-Request-ID" not in response.text


def test_missing_token_returns_401_against_the_real_app(client: AsgiClient) -> None:
    # holahost-auth answers 401 from middleware, not via fastapi.HTTPException — this is
    # the one test proving the real stack refuses an unauthenticated request, rather than
    # the fakes in test_router.py matching it.
    response = client.get(
        "/api/rag-documents/documents/8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
        headers={"X-Request-ID": "e2e-test-request-id"},  # no Authorization at all
    )

    assert response.status_code == 401
    assert response.json() == {
        "error": {"code": "UnauthorizedError", "message": "unauthorized", "details": {}}
    }


def test_an_upload_writes_two_lines_that_one_request_id_finds(
    client: AsgiClient, auth_headers: dict[str, str], indexing: DrainedQueue
) -> None:
    """The request's line says the upload was accepted; the task's says what became of it,
    stage by stage. One `request_id` finds both.

    Without `stage_ms` a slow run is one opaque `duration_ms` — a scanned PDF that takes its
    time in parse looks exactly like a large document in embed. Without `top_score` there is
    no way to tell "the threshold is too high" from "this document has no answer".
    """
    with completion_events() as events:
        document_id = _create(client, auth_headers)
        indexing.drain()
        searched = client.post(
            f"{_DOCUMENTS}/{document_id}/search",
            json={"query": "what time is check-in"},
            headers=auth_headers,
        )
        assert searched.status_code == 200, searched.text

    accepted = next(e for e in events if e["route"] == "POST /documents")
    indexed = next(e for e in events if e["route"] == "TASK index_document")
    search = next(e for e in events if e["route"] == "POST /documents/{id}/search")

    assert accepted["request_id"] == indexed["request_id"] == "e2e-test-request-id"
    assert accepted.get("stage_ms") is None, "accepting an upload runs no stage"
    assert indexed["outcome"] == "success"
    assert (indexed["sub"], indexed["document_id"]) == ("user-123", document_id)
    assert (indexed["version"], indexed["attempt"]) == (1, 1)
    assert set(indexed["stage_ms"]) == {"parse", "chunk", "embed", "persist"}
    assert all(ms >= 0 for ms in indexed["stage_ms"].values())
    # `persist` is booked as the remainder, so the four sum to the run's own duration.
    assert sum(indexed["stage_ms"].values()) <= indexed["duration_ms"] + 1.0

    assert search["top_score"] is not None, "the sample query matches this text"
    assert 0.0 <= search["top_score"] <= 1.0
