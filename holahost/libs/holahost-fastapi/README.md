# holahost-fastapi

The platform's HTTP rules, bound to FastAPI.

A Holahost service serves its contract from one of two web stacks — FastAPI, or Django REST
Framework — and the platform treats them as equals. The rules both obey are stated once, in
[`holahost-http`](../holahost-http/README.md) and
[`holahost-auth`](../holahost-auth/README.md), which know neither framework. This library is
one of the two bindings; its peer is the web half of
[`holahost-django`](../holahost-django/README.md), and the two export the same names for the
same roles.

## What it provides

| Name | Role | Peer in `holahost-django` |
|---|---|---|
| `create_edge_app` | the application with the platform's edge in front of it: the four middleware in the platform's order, every router under the base path, the exception mapping registered | `create_edge_app` (with `service_settings`) |
| `register_error_handlers` | FastAPI's and Starlette's exception types → `holahost_http.ErrorAnswers`; called by `create_edge_app` | `error_handlers` (named in `service_settings`) |
| `current_token` | a route's typed handle on the caller the edge validated, as a dependency | `current_token` |
| `bearer_scheme` | the bearer-token declaration for the generated schema — declares, never enforces | — |
| `error_schemas` | the published shape of the platform's own errors, as Pydantic models for a service's `responses=` | — |

## What it does not provide

- **The rules themselves.** The middleware, their order, what an exception is answered with
  and the completion event each answer writes are `holahost-http`'s; token validation is
  `holahost-auth`'s. Both stacks run the same code for them, so a refusal is the same under
  either by construction rather than by two copies kept in step.
- **Persistence.** The SQLAlchemy binding is
  [`holahost-sqlalchemy`](../holahost-sqlalchemy/README.md); this library imports no ORM.

## Wiring a service

```python
from holahost_auth import HolahostAuthMiddleware
from holahost_fastapi import create_edge_app
from holahost_http import Middleware

app = create_edge_app(
    title="…",
    description="…",
    api_base_url="/api/<svc>",
    routers=[health_router, router],
    authentication=Middleware(
        HolahostAuthMiddleware, config=auth_config, public_paths=("/api/<svc>/health",)
    ),
    rate_limiter=rate_limiter,
    bucket_for=bucket_for,
    max_request_body_size=MAX_BODY,
    missing_request_id_error=MalformedRequestError(),
    error_contract=ERROR_CONTRACT,
)
```

```python
@router.post("/things")
def create(
    request: Request,
    caller: Annotated[TokenContext, Depends(current_token)],
) -> ThingResponse:
    add_log_fields(request.scope, kind="thing")   # holahost_http: the ASGI scope, not the request
    ...
```

`authentication` is a `holahost_http.Middleware` — a framework-free description of a
middleware and its arguments. `create_edge_app` turns the platform's stack into the objects
Starlette takes; a service never builds a Starlette `Middleware` for the edge itself.

What a route shares with the edge — the request id, the timer, the caller, the fields of
its completion event — travels in the ASGI scope, which is why `holahost-http`'s functions
take `request.scope`: the one description of a request that both frameworks have.

## Behaviour worth knowing

- A body that is not JSON at all is answered `InvalidPayloadError` with
  `details.field = "body"`, not the character offset FastAPI locates the failure at — the
  offset names no field, and the Django stack has none to give.
- A bare `Exception` is answered by a handler Starlette binds *outside* the middleware
  stack, so that one response does not pass back through `RequestIdMiddleware`; the handler
  echoes `X-Request-ID` itself.
