"""What `docker-compose.yml` says, for the tests that run the image's commands.

Read from the file rather than repeated: the worker's command, the broker's image and its
account are what the deploy runs, and a test holding its own copy would go on passing after
the file changed.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

_COMPOSE = Path(__file__).resolve().parents[3] / "docker-compose.yml"


@cache
def _services() -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load(_COMPOSE.read_text())["services"]
    return services


def worker_command() -> list[str]:
    """The worker container's command, as the image runs it."""
    command: list[str] = _services()["worker"]["command"]
    return list(command)


def broker_image() -> str:
    image: str = _services()["rabbitmq"]["image"]
    return image


def broker_account() -> tuple[str, str]:
    environment = _services()["rabbitmq"]["environment"]
    return environment["RABBITMQ_DEFAULT_USER"], environment["RABBITMQ_DEFAULT_PASS"]
