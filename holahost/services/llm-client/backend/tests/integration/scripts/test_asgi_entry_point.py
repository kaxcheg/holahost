"""The container's command, run as the container runs it — once per web stack.

Every other test here drives an application object in this process. This one starts the
service the way its image does: `python -m uvicorn scripts.asgi:app`, a process of its
own, with `WEB_STACK` in its environment saying which stack to serve. It is the only test
of three things nothing in-process can show: that `scripts.asgi` picks the entry point the
variable names, that the application it finds is one a real server can start (the ASGI
lifespan included, which Django's own handler refuses), and that a request through a real
socket reaches the edge and the database on the thread the server gives it.

No generation is asked for: that would call the vendor, and a process of its own cannot be
handed a scripted one. What is asked is everything up to it — health, which reads the
database, and the edge's refusals — and one request that passes the edge and is refused by
the use case, which proves the route, the schema and the registry are all in place.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from tests.integration.conftest import service_env

from interface.http.api_base import API_BASE_URL

pytestmark = pytest.mark.integration

_BACKEND_ROOT = Path(__file__).resolve().parents[3]
_STARTUP_TIMEOUT_SECONDS = 60.0


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(params=["fastapi", "django"])
def served(request: pytest.FixtureRequest, pg_dsn: str, jwks_url: str) -> Iterator[tuple[str, str]]:
    """The service, served by uvicorn in a process of its own, on the suite's database;
    yields the stack's name and the base URL it listens on."""
    web_stack: str = request.param
    port = _free_port()
    env = {
        **os.environ,
        **service_env(pg_dsn, jwks_url),
        "WEB_STACK": web_stack,
        "PYTHONPATH": "app",
    }
    # The command is the image's own, with a port of this test's choosing.
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "uvicorn",
            "scripts.asgi:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=_BACKEND_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_healthy(process, base_url)
        yield web_stack, base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()


def _wait_until_healthy(process: subprocess.Popen[str], base_url: str) -> None:
    deadline = time.monotonic() + _STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            pytest.fail(f"the server exited with {process.returncode} before serving:\n{output}")
        try:
            if httpx.get(f"{base_url}{API_BASE_URL}/health", timeout=2).status_code == 200:
                return
        except httpx.TransportError:
            pass  # not listening yet
        time.sleep(0.5)
    pytest.fail(f"the server was not healthy within {_STARTUP_TIMEOUT_SECONDS:.0f}s")


def test_the_image_s_command_serves_the_stack_it_was_built_for(
    served: tuple[str, str], make_token: Callable[..., str]
) -> None:
    web_stack, base_url = served
    generate = f"{base_url}{API_BASE_URL}/generate"
    headers = {
        "Authorization": f"Bearer {make_token(sub='svc-entry', client_id='svc-entry')}",
        "X-Request-ID": f"entry-point-{web_stack}",
    }

    with httpx.Client(timeout=30) as client:
        # Health answered through a real socket: the database is reached from the thread
        # the server runs the request on.
        assert client.get(f"{base_url}{API_BASE_URL}/health").json() == {"status": "ok"}

        # Refused by the edge, before the application: no request id, then no token.
        assert client.post(generate, json={}).status_code == 422
        assert client.post(generate, json={}, headers={"X-Request-ID": "r"}).status_code == 401

        # Past the edge, into the application and out of the use case: the route exists,
        # the body was parsed, the registry was consulted — and no vendor was called.
        refused = client.post(
            generate,
            json={"model": "no-such-model", "messages": [{"role": "user", "content": "hi"}]},
            headers=headers,
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"]["code"] == "UnknownModelError"
        # Echoed by the edge on a response the application produced, on either stack.
        assert refused.headers["X-Request-ID"] == f"entry-point-{web_stack}"
