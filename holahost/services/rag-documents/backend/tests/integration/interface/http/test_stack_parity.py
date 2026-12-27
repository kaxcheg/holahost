"""One contract, two stacks: the same request is answered the same way by both.

The service publishes one document (`docs/openapi.json`) and serves it from FastAPI over
SQLAlchemy or from Django REST Framework over Django ORM, whichever the image was built
for. A caller must not be able to tell which — so here the two real applications sit side
by side on one database, every request is sent to both, and the answers are compared whole:
status and body.

Each case also pins the status it expects of the FastAPI stack. Without it, two stacks
that both answered `500` would agree perfectly.

Two more things only this arrangement can show: a document written through one stack is
the same document read through the other, in the same words (`TestOneDatabaseTwoStacks`).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from holahost_http.testing import AsgiClient
from httpx import Response
from tests._support.worker import DrainedQueue, Stack
from tests.integration.interface.http.conftest import storage_of

pytestmark = pytest.mark.integration

_DOCUMENTS = "/api/rag-documents/documents"
_ABSENT_ID = "8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b"
_GUIDEBOOK = (
    b"Check-in is at 15:00. Check-out is at 11:00. "
    b"The wifi password is posted on the fridge. "
    b"Parking is available in the garage behind the building. "
    b"For any issues, contact the host through the platform messaging system. "
    b"Quiet hours are from 22:00 to 08:00."
)
_TEXT_FILE = {"file": ("guide.txt", _GUIDEBOOK, "text/plain")}


def _answer(response: Response) -> tuple[int, Any]:
    return response.status_code, (response.json() if response.content else None)


# (name, expected status, method, path, request keyword arguments)
_REFUSALS: list[tuple[str, int, str, str, dict[str, Any]]] = [
    ("a document that does not exist", 404, "GET", f"{_DOCUMENTS}/{_ABSENT_ID}", {}),
    ("a malformed document id", 422, "GET", f"{_DOCUMENTS}/not-a-uuid", {}),
    ("a delete of a document that does not exist", 404, "DELETE", f"{_DOCUMENTS}/{_ABSENT_ID}", {}),
    ("an upload without its file", 422, "POST", _DOCUMENTS, {"data": {"name": "Guidebook"}}),
    ("an upload without its name", 422, "POST", _DOCUMENTS, {"files": _TEXT_FILE}),
    (
        "an upload with an empty name",
        422,
        "POST",
        _DOCUMENTS,
        {"files": _TEXT_FILE, "data": {"name": ""}},
    ),
    (
        "an upload with a name of spaces",
        422,
        "POST",
        _DOCUMENTS,
        {"files": _TEXT_FILE, "data": {"name": "   "}},
    ),
    ("an upload sent as JSON", 422, "POST", _DOCUMENTS, {"json": {"name": "Guidebook"}}),
    (
        "a file of an unsupported type",
        415,
        "POST",
        _DOCUMENTS,
        {
            "files": {"file": ("blob.bin", b"\x00\xff\xfe\x00binary", "application/octet-stream")},
            "data": {"name": "Blob"},
        },
    ),
    (
        "a replace of a document that does not exist",
        404,
        "PUT",
        f"{_DOCUMENTS}/{_ABSENT_ID}",
        {"files": _TEXT_FILE},
    ),
    (
        "a replace with a malformed id and no file",
        422,
        "PUT",
        f"{_DOCUMENTS}/not-a-uuid",
        {"data": {"name": "x"}},
    ),
    ("a search without a query", 422, "POST", f"{_DOCUMENTS}/{_ABSENT_ID}/search", {"json": {}}),
    (
        "a search whose query is not a string",
        422,
        "POST",
        f"{_DOCUMENTS}/{_ABSENT_ID}/search",
        {"json": {"query": 5}},
    ),
    (
        "a search with an empty query",
        422,
        "POST",
        f"{_DOCUMENTS}/{_ABSENT_ID}/search",
        {"json": {"query": ""}},
    ),
    (
        "a search body that is not an object",
        422,
        "POST",
        f"{_DOCUMENTS}/{_ABSENT_ID}/search",
        {"json": ["query"]},
    ),
    (
        "a search body that is not JSON",
        422,
        "POST",
        f"{_DOCUMENTS}/{_ABSENT_ID}/search",
        {"content": b"{not json", "headers": {"Content-Type": "application/json"}},
    ),
    (
        "a search in a document that does not exist",
        404,
        "POST",
        f"{_DOCUMENTS}/{_ABSENT_ID}/search",
        {"json": {"query": "check-in"}},
    ),
    ("a path no route matches", 404, "GET", "/api/rag-documents/nothing-here", {}),
    ("a method the collection does not take", 405, "GET", _DOCUMENTS, {}),
    ("a method a document does not take", 405, "PATCH", f"{_DOCUMENTS}/{_ABSENT_ID}", {}),
    ("an OPTIONS request", 405, "OPTIONS", f"{_DOCUMENTS}/{_ABSENT_ID}", {}),
    ("a HEAD request", 405, "HEAD", f"{_DOCUMENTS}/{_ABSENT_ID}", {}),
]


class TestRefusalsAreAnsweredAlike:
    @pytest.mark.parametrize(
        ("expected_status", "method", "path", "kwargs"),
        [case[1:] for case in _REFUSALS],
        ids=[case[0] for case in _REFUSALS],
    )
    def test_both_stacks_give_the_same_answer(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        expected_status: int,
        method: str,
        path: str,
        kwargs: dict[str, Any],
    ) -> None:
        headers = {**auth_headers, **kwargs.get("headers", {})}
        request = {**kwargs, "headers": headers}

        from_fastapi = fastapi_client.request(method, path, **request)
        from_django = django_client.request(method, path, **request)

        assert from_fastapi.status_code == expected_status, from_fastapi.text
        if method == "HEAD":
            # A HEAD answer has no body to compare, on either stack.
            assert from_django.status_code == expected_status
        else:
            assert _answer(from_django) == _answer(from_fastapi)


class TestOneDatabaseTwoStacks:
    """What one stack stores the other serves — in the same words — and what one stack's
    application accepted, the other stack's worker indexes."""

    @pytest.mark.parametrize(("writer", "reader"), [("fastapi", "django"), ("django", "fastapi")])
    def test_a_document_is_the_same_document_through_either_stack(
        self,
        request: pytest.FixtureRequest,
        auth_headers: dict[str, str],
        shared_indexing: DrainedQueue,
        writer: Stack,
        reader: Stack,
    ) -> None:
        writing: AsgiClient = request.getfixturevalue(f"{writer}_client")
        reading: AsgiClient = request.getfixturevalue(f"{reader}_client")

        created = writing.post(
            _DOCUMENTS, files=_TEXT_FILE, data={"name": "Guidebook"}, headers=auth_headers
        )
        assert created.status_code == 202, created.text
        url = f"{_DOCUMENTS}/{created.json()['document_id']}"
        # Field for field, timestamps included: both stacks spell a datetime the same way.
        assert _answer(reading.get(url, headers=auth_headers)) == (200, created.json())

        # Indexed by the worker of the stack that did not accept it.
        shared_indexing.drain(storage_of(reader))

        document = writing.get(url, headers=auth_headers).json()
        assert document["status"] == "indexed"
        assert _answer(reading.get(url, headers=auth_headers)) == (200, document)

        # One search, asked of both: the same chunks with the same scores, since both
        # run the same query against the same rows.
        query = {"query": "what time is check-in"}
        found_by_reader = reading.post(f"{url}/search", json=query, headers=auth_headers)
        found_by_writer = writing.post(f"{url}/search", json=query, headers=auth_headers)
        assert found_by_reader.status_code == 200, found_by_reader.text
        assert found_by_reader.json()["chunks"], "the sample query matches this text"
        assert found_by_reader.json() == found_by_writer.json()

        # Replaced through the one that did not write it, read back through the one that did.
        replaced = reading.put(
            url,
            files={"file": ("guide.md", _GUIDEBOOK, "text/markdown")},
            data={"name": "Renamed"},
            headers=auth_headers,
        )
        assert replaced.status_code == 202, replaced.text
        assert replaced.json()["name"] == "Renamed"
        assert replaced.json()["created_at"] == document["created_at"]
        assert _answer(writing.get(url, headers=auth_headers)) == (200, replaced.json())

        shared_indexing.drain(storage_of(writer))

        assert writing.get(url, headers=auth_headers).json()["mime_type"] == "text/markdown"
        assert _answer(reading.delete(url, headers=auth_headers)) == (204, None)
        assert writing.get(url, headers=auth_headers).status_code == 404

    def test_a_refused_upload_reads_alike_through_either_stack(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        shared_indexing: DrainedQueue,
    ) -> None:
        """The second half of the contract — a refusal the worker found, in `failure` —
        spelled the same by both."""
        created = fastapi_client.post(
            _DOCUMENTS,
            files={"file": ("short.txt", b"too short", "text/plain")},
            data={"name": "Short"},
            headers=auth_headers,
        )
        assert created.status_code == 202, created.text
        url = f"{_DOCUMENTS}/{created.json()['document_id']}"

        shared_indexing.drain(storage_of("django"))

        from_fastapi = fastapi_client.get(url, headers=auth_headers)
        assert from_fastapi.json()["failure"] == {
            "code": "EmptyDocumentError",
            "details": {"min_chars": 200},
        }
        assert _answer(django_client.get(url, headers=auth_headers)) == _answer(from_fastapi)
        query = {"query": "check-in"}
        assert _answer(
            django_client.post(f"{url}/search", json=query, headers=auth_headers)
        ) == _answer(fastapi_client.post(f"{url}/search", json=query, headers=auth_headers))

    def test_another_subject_s_document_is_absent_through_either_stack(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        shared_indexing: DrainedQueue,
        make_token: Any,
    ) -> None:
        """Isolation is the database's, so it holds across stacks too: what one subject
        stored through FastAPI, another cannot reach through Django."""
        created = fastapi_client.post(
            _DOCUMENTS, files=_TEXT_FILE, data={"name": "Private"}, headers=auth_headers
        )
        assert created.status_code == 202, created.text
        url = f"{_DOCUMENTS}/{created.json()['document_id']}"
        strangers_token = make_token(sub=f"user-{uuid.uuid4().hex}", client_id="cli-1")
        stranger = {
            "Authorization": f"Bearer {strangers_token}",
            "X-Request-ID": "e2e-test-request-id",
        }

        assert _answer(django_client.get(url, headers=stranger)) == _answer(
            fastapi_client.get(url, headers=stranger)
        )
        assert django_client.get(url, headers=stranger).status_code == 404
        assert django_client.delete(url, headers=stranger).status_code == 404
        assert fastapi_client.get(url, headers=auth_headers).status_code == 200
