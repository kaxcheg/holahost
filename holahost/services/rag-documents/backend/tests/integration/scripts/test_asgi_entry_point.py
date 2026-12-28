"""The container's commands, run as the containers run them — once per web stack.

Every other test here drives an application object in this process. This one starts the
service the way its image does: `python -m uvicorn scripts.asgi:app`, a process of its
own, with `WEB_STACK` in its environment saying which stack to serve — and beside it the
worker, the same image's other command, on a real RabbitMQ. It is the only test of what
nothing in-process can show: that `scripts.asgi` picks the entry point the variable names,
that the application it finds is one a real server can start (the ASGI lifespan included,
which Django's own handler refuses), that a request through a real socket reaches the
database on the thread the server gives it, and that an upload it accepted is indexed by
the worker and read back as a caller polls for it.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from testcontainers.community.rabbitmq import RabbitMqContainer
from tests.integration.scripts.conftest import process_env, worker_process

pytestmark = pytest.mark.integration

_BACKEND_ROOT = Path(__file__).resolve().parents[3]
_STARTUP_TIMEOUT_SECONDS = 120.0
_GUIDEBOOK = (
    b"Check-in is at 15:00. Check-out is at 11:00. "
    b"The wifi password is posted on the fridge. "
    b"Parking is available in the garage behind the building. "
    b"For any issues, contact the host through the platform messaging system."
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(params=["fastapi", "django"])
def served(
    request: pytest.FixtureRequest,
    pg_dsn: str,
    jwks_url: str,
    broker: RabbitMqContainer,
    tmp_path: Path,
) -> Iterator[tuple[str, str]]:
    """The service, served by uvicorn in a process of its own, on the suite's database, with
    its worker beside it on a real broker; yields the stack's name and the base URL it
    listens on."""
    web_stack: str = request.param
    port = _free_port()
    env = process_env(web_stack, pg_dsn, jwks_url, broker)
    with worker_process(env, tmp_path / "worker.log"):
        yield from _serve(web_stack, port, env)


def _serve(web_stack: str, port: int, env: dict[str, str]) -> Iterator[tuple[str, str]]:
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
            if httpx.get(f"{base_url}/api/rag-documents/health", timeout=2).status_code == 200:
                return
        except httpx.TransportError:
            pass  # not listening yet
        time.sleep(0.5)
    pytest.fail(f"the server was not healthy within {_STARTUP_TIMEOUT_SECONDS:.0f}s")


def _poll_until_done(client: httpx.Client, url: str, headers: dict[str, str]) -> str:
    """The contract's polling interval: 1 s, doubling, at most 10 s."""
    deadline = time.monotonic() + _STARTUP_TIMEOUT_SECONDS * 2
    pause = 1.0
    while time.monotonic() < deadline:
        read = client.get(url, headers=headers)
        assert read.status_code == 200, read.text
        status: str = read.json()["status"]
        if status != "pending":
            return status
        time.sleep(pause)
        pause = min(pause * 2, 10.0)
    pytest.fail("the upload stayed pending")


def test_the_image_s_commands_serve_and_index_on_the_stack_they_were_built_for(
    served: tuple[str, str], make_token: Callable[..., str]
) -> None:
    web_stack, base_url = served
    documents = f"{base_url}/api/rag-documents/documents"
    headers = {
        "Authorization": f"Bearer {make_token(sub='user-entry', client_id='cli-1')}",
        "X-Request-ID": f"entry-point-{web_stack}",
    }

    with httpx.Client(timeout=60) as client:
        created = client.post(
            documents,
            files={"file": ("guide.txt", _GUIDEBOOK, "text/plain")},
            data={"name": "Guidebook"},
            headers=headers,
        )
        assert created.status_code == 202, created.text
        # Echoed by the edge on a response the application produced, on either stack.
        assert created.headers["X-Request-ID"] == f"entry-point-{web_stack}"
        url = f"{documents}/{created.json()['document_id']}"

        # As a caller follows an upload: read it again, backing off, until it is done.
        status = _poll_until_done(client, url, headers)
        assert status == "indexed"

        found = client.post(f"{url}/search", json={"query": "check-in time"}, headers=headers)
        assert found.status_code == 200, found.text
        assert found.json()["chunks"]

        assert client.delete(url, headers=headers).status_code == 204
        assert client.get(url, headers=headers).status_code == 404
        # Refused by the edge, before the application: no token at all.
        assert client.get(url, headers={"X-Request-ID": "r"}).status_code == 401
