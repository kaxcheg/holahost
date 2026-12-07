"""One contract, two stacks: the same request is answered the same way by both.

The service publishes one document (`docs/openapi.json`) and serves it from FastAPI over
SQLAlchemy or from Django REST Framework over Django ORM, whichever the image was built
for. A caller must not be able to tell which — so here the two real applications sit side
by side on one database, every request is sent to both, and the answers are compared whole:
status and body.

Each case also pins the status it expects of the FastAPI stack. Without it, two stacks
that both answered `500` would agree perfectly.

The request schema is where the two frameworks differ most by default — Pydantic in strict
mode against DRF's lenient stock fields — so most of the cases are about a body: a wrong
type, an unknown field, a missing one, each of which has to be refused, and for the same
`details.field`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from holahost_http.testing import AsgiClient
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from httpx import Response
from sqlalchemy import text
from tests._support.builders import HAIKU, make_generation, make_usage
from tests._support.fakes import FakeClock, ScriptedGenerationProvider
from tests._support.generate import ok

from application.ports.generation import GenerationProvider
from interface.http.api_base import API_BASE_URL

pytestmark = pytest.mark.integration

_URL = f"{API_BASE_URL}/generate"
_MESSAGES = [{"role": "user", "content": "What time is check-in?"}]


def _body(**fields: object) -> dict[str, object]:
    return {"model": "fast", "system": "You answer guests.", "messages": _MESSAGES, **fields}


def _answer(response: Response) -> tuple[int, Any]:
    return response.status_code, (response.json() if response.content else None)


# (name, expected status, method, path, request keyword arguments)
_REFUSALS: list[tuple[str, int, str, str, dict[str, Any]]] = [
    ("a body without its model", 422, "POST", _URL, {"json": {"messages": _MESSAGES}}),
    ("a body without its messages", 422, "POST", _URL, {"json": {"model": "fast"}}),
    ("an empty body", 422, "POST", _URL, {"json": {}}),
    ("a misspelt field", 422, "POST", _URL, {"json": _body(max_token=5)}),
    (
        "a misspelt field beside a wrong type",
        422,
        "POST",
        _URL,
        {"json": _body(max_token=5, temperature="warm")},
    ),
    (
        "a misspelt message field",
        422,
        "POST",
        _URL,
        {"json": _body(messages=[{"role": "user", "text": "hi"}])},
    ),
    ("a model that is not a string", 422, "POST", _URL, {"json": _body(model=5)}),
    ("a system instruction that is null", 422, "POST", _URL, {"json": _body(system=None)}),
    ("messages that are not a list", 422, "POST", _URL, {"json": _body(messages="hello")}),
    ("a message that is not an object", 422, "POST", _URL, {"json": _body(messages=["hello"])}),
    (
        "a message content that is not a string",
        422,
        "POST",
        _URL,
        {"json": _body(messages=[{"role": "user", "content": 5}])},
    ),
    ("a boolean ceiling", 422, "POST", _URL, {"json": _body(max_tokens=True)}),
    ("a fractional ceiling", 422, "POST", _URL, {"json": _body(max_tokens=5.0)}),
    ("a ceiling sent as a string", 422, "POST", _URL, {"json": _body(max_tokens="5")}),
    ("a boolean temperature", 422, "POST", _URL, {"json": _body(temperature=True)}),
    ("a temperature sent as a string", 422, "POST", _URL, {"json": _body(temperature="0.5")}),
    ("stop sequences that are not a list", 422, "POST", _URL, {"json": _body(stop="\n")}),
    ("a stop sequence that is not a string", 422, "POST", _URL, {"json": _body(stop=["a", 5])}),
    ("a body that is not an object", 422, "POST", _URL, {"json": ["model"]}),
    (
        "a body that is not JSON",
        422,
        "POST",
        _URL,
        {"content": b"{not json", "headers": {"Content-Type": "application/json"}},
    ),
    # Past the schema, refused by the use case — the same answer either way, since it is
    # the same use case.
    ("a model the registry does not know", 400, "POST", _URL, {"json": _body(model="huge")}),
    ("no messages at all", 422, "POST", _URL, {"json": _body(messages=[])}),
    ("a temperature out of range", 422, "POST", _URL, {"json": _body(temperature=3.0)}),
    ("an empty stop sequence", 422, "POST", _URL, {"json": _body(stop=[""])}),
    ("a ceiling below one", 422, "POST", _URL, {"json": _body(max_tokens=0)}),
    (
        "an idempotency key past its limit",
        422,
        "POST",
        _URL,
        {"json": _body(), "headers": {"Idempotency-Key": "k" * 129}},
    ),
    ("a path no route matches", 404, "GET", f"{API_BASE_URL}/nothing-here", {}),
    ("a method generation does not take", 405, "GET", _URL, {}),
    ("an OPTIONS request", 405, "OPTIONS", _URL, {}),
]


@pytest.fixture
def auth_headers(make_token: Callable[..., str]) -> dict[str, str]:
    """A caller of this test's own, in place of the suite's fixed one.

    The rate limiter is one object for the process, so here it counts for both stacks at
    once — and this module sends more generation requests than one user is allowed in the
    window. A fresh subject per test starts each from an empty counter; the client stays
    the suite's, since the usage log is keyed by it.
    """
    token = make_token(sub=f"user-{uuid.uuid4().hex}", client_id="cli-1")
    return {"Authorization": f"Bearer {token}", "X-Request-ID": "e2e-test-request-id"}


@pytest.fixture
def vendor(use_provider: Callable[[GenerationProvider], None]) -> ScriptedGenerationProvider:
    """A scripted vendor with one answer per stack to give — no test reaches a real one."""
    answer = make_generation(text="From 15:00.", usage=make_usage(120, 8))
    scripted = ScriptedGenerationProvider(
        FakeClock(), {HAIKU.id.value: [ok(generation=answer), ok(generation=answer)]}
    )
    use_provider(scripted)
    return scripted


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
        vendor: ScriptedGenerationProvider,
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
        assert _answer(from_django) == _answer(from_fastapi)
        # A refusal is a refusal on both: neither stack paid the vendor for it.
        assert vendor.calls == []


class TestAnswersAreAlike:
    def test_a_generation_is_answered_in_the_same_words(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        vendor: ScriptedGenerationProvider,
    ) -> None:
        body = _body(max_tokens=300, temperature=1, stop=["\n\n"])

        from_fastapi = fastapi_client.post(_URL, json=body, headers=auth_headers)
        from_django = django_client.post(_URL, json=body, headers=auth_headers)

        assert from_fastapi.status_code == 200, from_fastapi.text
        assert _answer(from_django) == _answer(from_fastapi)
        # And asked of the vendor in the same words: what each stack parsed out of one
        # body is the same command.
        first, second = vendor.calls
        assert (first.system, first.max_tokens, first.temperature, first.stop) == (
            second.system,
            second.max_tokens,
            second.temperature,
            second.stop,
        )
        assert [m.text for m in first.messages] == [m.text for m in second.messages]

    def test_optional_fields_left_out_reach_the_use_case_as_absent(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        vendor: ScriptedGenerationProvider,
    ) -> None:
        body = {"model": "fast", "messages": _MESSAGES}

        from_fastapi = fastapi_client.post(_URL, json=body, headers=auth_headers)
        from_django = django_client.post(_URL, json=body, headers=auth_headers)

        assert from_fastapi.status_code == 200, from_fastapi.text
        assert _answer(from_django) == _answer(from_fastapi)
        first, second = vendor.calls
        assert (first.system, first.temperature, first.stop) == ("", None, None)
        assert (second.system, second.temperature, second.stop) == ("", None, None)
        assert first.max_tokens == second.max_tokens

    def test_what_one_stack_spent_the_other_counts_against_the_budget(
        self,
        fastapi_client: AsgiClient,
        django_client: AsgiClient,
        auth_headers: dict[str, str],
        vendor: ScriptedGenerationProvider,
        uow: SqlAlchemyUnitOfWork,
    ) -> None:
        """One usage log under both stacks: each generation is one row in it, whichever
        stack served the request — the budget is the environment's, not a stack's."""
        fastapi_client.post(_URL, json=_body(), headers=auth_headers)
        django_client.post(_URL, json=_body(), headers=auth_headers)

        with uow:
            rows = list(
                uow.connection().execute(
                    text("SELECT client_id, input_tokens, output_tokens FROM usage_records")
                )
            )

        assert sorted(tuple(row) for row in rows) == [("cli-1", 120, 8), ("cli-1", 120, 8)]
