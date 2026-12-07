"""The real-app `client` fixture the end-to-end tests in this directory build on — once
per web stack.

The database, the token issuer and the two applications are built one level up
(`tests/integration/conftest.py`), where the adapter tests share them.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from holahost_http import ASGIApp
from holahost_http.testing import AsgiClient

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
def client(request: pytest.FixtureRequest) -> AsgiClient:
    """The real application, once per web stack — so every test taking this fixture runs
    against both, with nothing in the test saying which.

    That is the point of having one set of end-to-end tests: the two stacks publish one
    contract, and a test that passed on one and was never run on the other would be the
    only thing asserting it. A test that compares the two answers side by side takes
    `fastapi_client` and `django_client` instead.
    """
    stack_client: AsgiClient = request.getfixturevalue(f"{request.param}_client")
    return stack_client


@pytest.fixture
def auth_headers(make_token: Callable[..., str]) -> dict[str, str]:
    token = make_token(sub="user-123", client_id="cli-1")
    return {"Authorization": f"Bearer {token}", "X-Request-ID": "e2e-test-request-id"}
