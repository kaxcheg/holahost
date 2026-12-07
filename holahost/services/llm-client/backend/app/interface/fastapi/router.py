"""The generation route — the FastAPI binding. Its peer is `interface/django/views.py`.

What the route *does* is in `interface/http/operations.py`, which both stacks call. What is
here is FastAPI's own half: the dependency graph that supplies the use case, the body and
header parameters, and the response model.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Security
from holahost_auth import TokenContext
from holahost_fastapi import bearer_scheme, current_token

from application.use_cases.generate import GenerateUseCase
from interface.fastapi.dependencies import get_generate_use_case
from interface.fastapi.error_schemas import GENERATE_RESPONSES
from interface.fastapi.schemas import (
    IDEMPOTENCY_KEY_DESCRIPTION,
    GenerateRequest,
    GenerateResponse,
)
from interface.http import operations

_bearer = bearer_scheme(
    "Platform-issued service JWT with `llm-client` in its audience. Budgets, limits and the "
    "exhaustion policy attach to its `client_id`."
)

# Prefix-free: the service's base path is applied once, for every router, by `app.py`. The bearer
# dependency is a declaration, not behaviour — the schema generator reads only the route
# signature, so a middleware-enforced requirement has to be stated here or it is absent from
# `docs/openapi.json`.
#
# `X-Request-ID` is required just as strictly and deliberately *not* declared: it is not the
# caller's to send (both entry paths attach it), and publishing it would undo
# `MalformedRequestError`'s muteness by naming the header a caller on the wrong path needs.
router = APIRouter(tags=["generation"], dependencies=[Security(_bearer)])


@router.post("/generate", response_model=GenerateResponse, responses=GENERATE_RESPONSES)
def generate(
    request: Request,
    body: GenerateRequest,
    token: Annotated[TokenContext, Depends(current_token)],
    use_case: Annotated[GenerateUseCase, Depends(get_generate_use_case)],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description=IDEMPOTENCY_KEY_DESCRIPTION)
    ] = None,
) -> GenerateResponse:
    result = operations.generate(
        request.scope,
        token,
        use_case,
        model=body.model,
        system=body.system,
        messages=[message.to_input() for message in body.messages],
        max_tokens=body.max_tokens,
        temperature=body.temperature,
        stop=body.stop,
        idempotency_key=idempotency_key,
    )
    return GenerateResponse.from_result(result)
