"""The service's one operation, as either web stack runs it.

What the route does once the framework has handed it its inputs — attach what was asked
for to the completion event, build the command from the caller's token and the body, run
the use case, write the success line — is the same work whichever framework did the
handing. It lives here once, so that the FastAPI route (`interface/fastapi/router.py`) and
the Django REST Framework view (`interface/django/views.py`) differ only in what is
genuinely a framework's: how a request is parsed and how an answer is shaped. Two copies
would be two services that happen to share a schema.

`scope` is the request's ASGI scope, where the edge left the request id and the timer. It
is the one description of a request both frameworks have, and each passes its own
request's.
"""

from __future__ import annotations

from collections.abc import Sequence

from holahost_auth import TokenContext
from holahost_http import Scope, add_log_fields, log_completion, request_state

from application.dto.generation import GenerateCmd, GenerateResult, MessageInput
from application.use_cases.generate import GenerateUseCase


def generate(
    scope: Scope,
    token: TokenContext,
    use_case: GenerateUseCase,
    *,
    model: str,
    system: str,
    messages: Sequence[MessageInput],
    max_tokens: int | None,
    temperature: float | None,
    stop: list[str] | None,
    idempotency_key: str | None,
) -> GenerateResult:
    """Generate an answer for the caller, and account for it.

    The caller is the token's, never the body's: `client_id` and `subject` reach the
    command from `token` alone.
    """
    # Before the use case runs, so a refusal's event names what was asked for as well.
    add_log_fields(scope, requested_model=model)
    result = use_case.execute(
        GenerateCmd(
            client_id=token.client_id,
            subject=token.subject,
            request_id=request_state(scope)["request_id"],
            model_ref=model,
            system=system,
            messages=list(messages),
            max_tokens=max_tokens,
            temperature=temperature,
            stop=stop,
            idempotency_key=idempotency_key,
        )
    )
    # Assembled by the library, as the refusal lines are, so one filter on `route` counts every
    # outcome of the route; `requested_model` comes from the fields attached above.
    log_completion(scope, outcome="success", fields=_success_fields(result))
    return result


def _success_fields(result: GenerateResult) -> dict[str, object]:
    return {
        "provider": result.provider,
        "model": result.model,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "provider_ms": result.provider_ms,
        "attempts": result.attempts,
        "provider_timeouts": result.provider_timeouts,
        "downgraded": result.downgraded,
        "failed_over": result.failed_over,
    }
