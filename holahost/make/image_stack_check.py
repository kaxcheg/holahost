"""Run inside a freshly built service image by `make ci-image`: the image carries the web
stack it was built for, and nothing of the other.

The platform's two stacks are equals, and an image is built for exactly one. What makes that
true is where each dependency is declared — a stack's own Poetry group, never `main` — and a
dependency declared in the wrong place breaks nothing a test run sees: a checkout installs
both groups. It shows only here, in the image, as the other stack's packages riding along —
or, the other way round, as an import that fails on the first request in production.

Usage, from the host: `docker run --rm -i <image> python - <stack> < image_stack_check.py`.
Standard library only: it runs on whatever the image has.
"""

from __future__ import annotations

import importlib.util
import os
import sys

STACKS: dict[str, tuple[str, ...]] = {
    "fastapi": (
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "holahost_fastapi",
        "holahost_sqlalchemy",
    ),
    "django": ("django", "rest_framework", "holahost_django"),
}
"""What each stack is made of, by importable name. A service that stores nothing may lack
its stack's persistence half; what it must never have is a name from the other column."""

REQUIRED: dict[str, tuple[str, ...]] = {
    "fastapi": ("fastapi", "holahost_fastapi"),
    "django": ("django", "rest_framework", "holahost_django"),
}
"""The part of a stack no image built for it can do without."""


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def problems(stack: str) -> list[str]:
    found: list[str] = []
    baked = os.environ.get("WEB_STACK")
    if baked != stack:
        found.append(f"the image's WEB_STACK is {baked!r}, but it was built for {stack!r}")
    found += [
        f"{module} is missing — the {stack} stack cannot start without it"
        for module in REQUIRED[stack]
        if not _installed(module)
    ]
    for other, modules in STACKS.items():
        if other == stack:
            continue
        found += [
            f"{module} is installed — it belongs to the {other} stack; declare it in that "
            f"stack's Poetry group, not in `main`"
            for module in modules
            if _installed(module)
        ]
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) != 1 or arguments[0] not in STACKS:
        print(f"usage: python - <{'|'.join(STACKS)}>", file=sys.stderr)
        return 2
    stack = arguments[0]
    found = problems(stack)
    for problem in found:
        print(f"{stack} image: {problem}", file=sys.stderr)
    if not found:
        print(f"{stack} image: carries its own stack and nothing of the other")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
