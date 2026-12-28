"""Every test starts from an environment without the tool's variables, whatever the shell has, and
none waits for real: the pauses between reads of an upload's status run on a fake clock."""

from __future__ import annotations

import os
from collections.abc import Iterator

import httpx
import pytest

from guest_reply import flows
from tests._support import FakeTime


@pytest.fixture(autouse=True)
def _no_holahost_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("HOLAHOST_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(flows, "_sleep", fake.sleep)
    monkeypatch.setattr(flows, "_clock", fake.clock)
    return fake


@pytest.fixture
def http() -> Iterator[httpx.Client]:
    with httpx.Client() as client:
        yield client
