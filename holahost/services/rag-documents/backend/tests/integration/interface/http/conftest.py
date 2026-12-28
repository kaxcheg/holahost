"""The real-app `client` fixture the end-to-end tests in this directory build on
(`test_app_end_to_end.py`, `test_grounding.py`) — once per web stack — and the queue double
they run on (`indexing`).

The database, the token issuer and the two applications are built one level up
(`tests/integration/conftest.py`), where the adapter tests share them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from fastapi import FastAPI, Request
from holahost_http import ASGIApp
from holahost_http.testing import AsgiClient
from tests._support.worker import DrainedQueue, Stack, run_storage

from interface.fastapi.dependencies import get_engine, get_indexing_queue
from interface.worker.index_document import RunStorage

WEB_STACKS = ("fastapi", "django")


# One client for both stacks, and neither stack's own: what it drives is an ASGI
# application, which both are.


@pytest.fixture(scope="session")
def fastapi_client(fastapi_app: FastAPI) -> AsgiClient:
    return AsgiClient(fastapi_app)


@pytest.fixture(scope="session")
def django_client(django_app: ASGIApp) -> AsgiClient:
    return AsgiClient(django_app)


@pytest.fixture(scope="session", params=WEB_STACKS)
def web_stack(request: pytest.FixtureRequest) -> Stack:
    stack: Stack = request.param
    return stack


@pytest.fixture(scope="session")
def client(web_stack: Stack, request: pytest.FixtureRequest) -> AsgiClient:
    """The real application, once per web stack — so every test taking this fixture runs
    against both, with nothing in the test saying which.

    That is the point of having one set of end-to-end tests: the two stacks publish one
    contract, and a test that passed on one and was never run on the other would be the
    only thing asserting it.
    """
    stack_client: AsgiClient = request.getfixturevalue(f"{web_stack}_client")
    return stack_client


def storage_of(stack: Stack) -> Callable[[], RunStorage]:
    """A worker's storage on `stack` — the FastAPI stack's on the application's own engine."""
    if stack == "fastapi":
        return lambda: run_storage("fastapi", get_engine())
    return lambda: run_storage("django")


@contextmanager
def _publishing_to(
    queue: DrainedQueue, fastapi_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Both applications publish to `queue` instead of the broker, for the length of a test.

    Without it an upload reaches the real adapter, pointed at a broker nothing listens on,
    and answers `503`.
    """

    # Annotated: FastAPI resolves an override's parameters by their types, as a route's.
    def publisher(request: Request) -> object:
        return queue.for_request(request.scope)

    fastapi_app.dependency_overrides[get_indexing_queue] = publisher
    monkeypatch.setattr("interface.django.dependencies.get_indexing_queue", queue.for_request)
    try:
        yield
    finally:
        fastapi_app.dependency_overrides.pop(get_indexing_queue, None)


@pytest.fixture
def indexing(
    web_stack: Stack,
    fastapi_app: FastAPI,
    django_app: ASGIApp,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[DrainedQueue]:
    """The queue double, drained by the worker's task function on the storage of the stack
    under test."""
    del django_app  # set up, so its dependencies module can be replaced
    queue = DrainedQueue(storage_of(web_stack))
    with _publishing_to(queue, fastapi_app, monkeypatch):
        yield queue


@pytest.fixture
def shared_indexing(
    fastapi_app: FastAPI, django_app: ASGIApp, monkeypatch: pytest.MonkeyPatch
) -> Iterator[DrainedQueue]:
    """One queue double both applications publish to, for a test that drives both and says
    whose worker drains it — `drain(storage_of(stack))`."""
    del django_app
    queue = DrainedQueue(storage_of("fastapi"))
    with _publishing_to(queue, fastapi_app, monkeypatch):
        yield queue


@pytest.fixture
def auth_headers(make_token: Callable[..., str]) -> dict[str, str]:
    token = make_token(sub="user-123", client_id="cli-1")
    return {"Authorization": f"Bearer {token}", "X-Request-ID": "e2e-test-request-id"}
