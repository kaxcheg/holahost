"""`WEB_STACK` names the stack an image was built for — and nothing else does."""

from __future__ import annotations

import pytest

from holahost_http import WEB_STACK_VARIABLE, WebStack, web_stack


def test_the_variable_is_the_one_the_dockerfile_bakes_in() -> None:
    # A platform contract: the Dockerfile's build argument, the image's environment and
    # this reader spell it the same way, or the switch switches nothing.
    assert WEB_STACK_VARIABLE == "WEB_STACK"


@pytest.mark.parametrize(
    ("value", "stack"), [("fastapi", WebStack.FASTAPI), ("django", WebStack.DJANGO)]
)
def test_a_named_stack_is_that_stack(value: str, stack: WebStack) -> None:
    assert web_stack({WEB_STACK_VARIABLE: value}) is stack


def test_neither_stack_is_assumed_when_none_is_named() -> None:
    # Nothing has baked the variable in: a test run, a script started from a checkout.
    # Whoever starts the process says which stack they mean — a default would be the
    # platform preferring one of two equals.
    with pytest.raises(RuntimeError, match="is not set") as refused:
        web_stack({})

    assert "fastapi, django" in str(refused.value)


@pytest.mark.parametrize("value", ["flask", "Django", "FASTAPI", "", " django"])
def test_anything_else_is_refused_rather_than_guessed(value: str) -> None:
    # A typo that fell back to some stack would start one nobody asked for — and run its
    # migration tool against the database.
    with pytest.raises(RuntimeError, match=WEB_STACK_VARIABLE):
        web_stack({WEB_STACK_VARIABLE: value})


def test_the_process_environment_is_read_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WEB_STACK_VARIABLE, "django")

    assert web_stack() is WebStack.DJANGO
