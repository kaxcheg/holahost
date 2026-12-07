"""`scripts.migrate` runs the migration tool of the stack the image was built for.

Which tool, and nothing about what the tools do: each one's run needs a database and is in
the integration suite (`test_migration_stacks.py`).
"""

from __future__ import annotations

import pytest
from holahost_http import WebStack

from scripts import migrate


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    tools: list[str] = []
    monkeypatch.setattr(
        migrate,
        "_MIGRATIONS",
        {
            WebStack.FASTAPI: lambda: tools.append("alembic"),
            WebStack.DJANGO: lambda: tools.append("django"),
        },
    )
    return tools


def test_every_stack_has_a_migration_tool() -> None:
    # A stack added to the platform without one here would start and never migrate.
    assert set(migrate._MIGRATIONS) == set(WebStack)


def test_the_fastapi_image_migrates_with_alembic(
    ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_STACK", "fastapi")

    migrate.main()

    assert ran == ["alembic"]


def test_the_django_image_migrates_with_django(
    ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_STACK", "django")

    migrate.main()

    assert ran == ["django"]


def test_outside_an_image_neither_tool_runs_until_a_stack_is_named(
    ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing has baked the variable in: a checkout, a test run. Neither stack is the
    # default — whoever runs the step says which database history they mean to extend.
    monkeypatch.delenv("WEB_STACK", raising=False)

    with pytest.raises(RuntimeError, match="WEB_STACK is not set"):
        migrate.main()

    assert ran == []


def test_a_stack_that_does_not_exist_runs_no_tool(
    ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A typo must not fall back to a default: it would run that stack's tool against the
    # database of an environment that was meant to run the other.
    monkeypatch.setenv("WEB_STACK", "flask")

    with pytest.raises(RuntimeError, match="WEB_STACK"):
        migrate.main()

    assert ran == []
