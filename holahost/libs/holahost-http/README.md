# holahost-http

The HTTP rules every Holahost service obeys, stated once and for no web framework: the
checks that have to happen before a request reaches a route, and what an exception is
answered with once a route has raised.

A service is served by one of two web stacks — FastAPI or Django REST Framework — and the
platform treats them as equals. This library is what both run; it imports neither, and an
import contract (`pyproject.toml`) holds it to that. Each stack has a binding that turns
these rules into its framework's own objects, and the two export the same names for the
same roles: [`holahost-fastapi`](../holahost-fastapi/README.md) and
[`holahost-django`](../holahost-django/README.md).

Consumed as a [path dependency](../../README.md#shared-libraries).

## Why these live in a library and not in a service

A framework reads a request body before the code a service writes gets to object. FastAPI
resolves a multipart form — the full read — ahead of an endpoint's dependencies; Django's
ASGI handler reads the whole body before a view or a Django middleware runs. A service that
expresses authentication, rate limiting or a size check the framework-native way therefore
accepts every byte of an oversized, unauthenticated, over-quota upload and only then
refuses it.

Nothing written inside a framework fixes that: the checks have to sit outside it, which
means plain ASGI middleware — the same four for every service, in front of either stack.

The answering half is here for a different reason: nothing about it is inventive and every
part is easy to get subtly wrong — answering an unpublished subclass as its published
ancestor rather than putting an undocumented identity on the wire; keeping the vocabulary
closed so an unmapped exception cannot leak a message; writing the completion event with
the same core for every outcome. Done once, with no framework in sight, a refusal is the
same under either stack by construction rather than by two copies kept in step.

## What it provides

| Piece | What it does |
|---|---|
| `RequestIdMiddleware` | Reads `X-Request-ID`, starts the request timer, echoes the header back. Never synthesizes one; refuses a request that arrived without it when given the service's own error. |
| `BodySizeLimitMiddleware` | 413 on `Content-Length` over the cap without reading the body; counts bytes for `chunked`, where no header exists to check. |
| `body_cap_for_upload` | Derives that cap from a service's own file-size limit, adding `MULTIPART_OVERHEAD_ALLOWANCE`. |
| `RateLimitMiddleware` | Consults the limiter before routing, so an over-quota caller is refused while its body is still on the wire. 429 + `Retry-After`. |
| `RateLimiter` / `InMemoryRateLimiter` | The port and a process-local, LRU-bounded implementation. |
| `edge_stack`, `wrap_in_edge` | The four middleware in the one order that works, as a list, and putting it in front of any ASGI application — what both bindings' `create_edge_app` are built on. |
| `Middleware` | A middleware and its arguments, described without building it: how a service hands the edge its authentication. |
| `PlatformError`, `error_envelope`, `send_platform_error` | The envelope `{"error": {code, message, details}}`, and writing it from middleware. An error may also owe response headers (`headers()`) and carry completion-event fields (`log_fields()`). |
| `MalformedRequestError`, `InvalidPayloadError`, `NotFoundError` | The three errors every service answers with, so their identity and `details` are one thing platform-wide. |
| `ErrorAnswers` | Exception -> status, envelope, headers and the completion event, driven by the service's own `contract`. Returns the answer as data; each binding turns it into its framework's response. |
| `log_rejection` | The `on_rejected` callback the middleware take, writing the platform's `op_completed` event. |
| `add_log_fields` | Attaches a route's own fields to its request's `op_completed`, for whichever code writes it. |
| `log_completion` | Writes `op_completed` for a request that reached a route — the route's success line and, through `ErrorAnswers`, a refusal's — with one core, so a filter on `route` counts every outcome. |
| `holahost_http.asgi` | The ASGI types (`Scope`, `Receive`, `Send`, `ASGIApp`, `Message`) and the few helpers the middleware need: `request_state`, `request_header`, `set_response_header`, `send_json`. |
| `web_stack`, `WebStack` | Which web stack the image was built for, read from `WEB_STACK`. |
| `holahost_http.testing` | `AsgiClient` and `JsonRoutes`: a test client and a tiny application that belong to neither framework. |

## The ASGI scope is the request

What a route shares with the edge — the request id, the timer, the validated caller, the
fields of its completion event — travels in the ASGI scope. So every function here that
needs "the request" takes the scope: it is the one description of a request both
frameworks have. A FastAPI route passes `request.scope`; a Django view passes
`holahost_django.auth.edge_scope(request)`.

```python
add_log_fields(scope, model=requested_model)
log_completion(scope, outcome="success")
```

## What it does not provide

**A framework's half.** Building a FastAPI application or Django's settings, mapping a
framework's own exception types onto `ErrorAnswers`, the dependency or the DRF classes a
route reads its caller through — those are the bindings'. Nothing here may import a web
framework or an ORM.

**The error taxonomy.** Which errors exist and which status each maps to is a service's
own contract, handed to its stack's binding as data. This library defines the envelope's
*shape*, the base class a service's error hierarchy inherits (`code` + `details_dict()`),
the two errors its own middleware raise (`PayloadTooLargeError`, `RateLimitExceededError`)
and the three every service turned out to need verbatim (`MalformedRequestError`,
`InvalidPayloadError`, `NotFoundError`). Everything else — a service's own sizes, formats
and domain refusals — stays in the service.

**An error's identity is its class name**, verbatim: `code` returns
`type(self).__name__`. Identity and the shape of `details` then live on one class, and a
value read out of a log greps back to the code that produced it. Renaming an error class
is a change to the wire contract, and should be reviewed as one.

**HTTP status on the exception.** `PlatformError` carries none. Where an error is raised
decides its status — a body refused unread is 413, parsed content that turned out too
large is 422 — so status is decided where the response is written, not stored on the
error.

**The `X-Request-ID` rejection's code.** The *rule* — every real entry path attaches the
header, so its absence means a misconfigured caller — is platform-wide and lives here.
What that violation is called on the wire is not: `RequestIdMiddleware` takes the error
and status as arguments, because this library has no taxonomy to draw a code from. Pass
no error and it observes without ever rejecting.

**Where the log line goes.** Middleware answers a request without reaching the service's
routes, so the completion-log line would go missing. Each middleware takes an optional
`on_rejected` callback (`RejectionLogger`) and hands back the scope and the outcome code.
Its *shape* is the platform's — `log_rejection` writes it — but the middleware do not
reach for that themselves: a caller assembling the stack by hand chooses, and one that
passes nothing gets silence rather than a surprise dependency.

## Middleware order

The order is the contract, and `edge_stack` is what enforces it — a service supplies *what*
runs, never *when*. A service does not call it: its stack's `create_edge_app` does, with the
same arguments under either binding.

```python
stack = edge_stack(
    authentication=Middleware(               # holahost-auth, built by the service
        HolahostAuthMiddleware,
        config=AuthConfig(),
        public_paths=(HEALTH_PATH,),         # also what exempts these from X-Request-ID
    ),
    rate_limiter=rate_limiter,
    bucket_for=bucket_for,
    max_request_body_size=body_cap_for_upload(MAX_UPLOAD_SIZE),
    reported_body_limit=MAX_UPLOAD_SIZE,
    missing_request_id_error=MalformedRequestError(),
)
app = wrap_in_edge(application, stack)       # any ASGI application
```

Resulting stack, outermost first, every position load-bearing:

| | Why there |
|---|---|
| `RequestIdMiddleware` | outermost, so a refusal by anything below still carries the caller's correlation id |
| `BodySizeLimitMiddleware` | before anything reads the body — see above |
| authentication | the only writer of `scope["state"]["token"]` |
| `RateLimitMiddleware` | keys on that token; above authentication it finds no caller and raises |

Written out per service that is four lines a reviewer checks by eye, in an order each
framework's own idiom gets backwards in its own way.

Authentication arrives already described because `holahost-auth` depends on this package
and not the other way round; the builder only decides where it sits. Its `public_paths` is
the single declaration of what needs no token, read back to exempt the same paths from the
`X-Request-ID` requirement — two lists would diverge silently in both directions.

There is no `on_rejected` argument above, and no logger: nothing about a rejection event
is the service's, so the builder gives `log_rejection` to all four middleware and the
library imports `holahost_observability.log_event` itself. An `authentication` described
carrying its own `on_rejected` is refused at build time rather than splitting the event
into two shapes.

## Deriving the body cap

`BodySizeLimitMiddleware` measures the **whole request body**, multipart framing included;
a service's own limit measures the **file inside it**. Passing the file limit straight
through as the cap therefore rejects a file of exactly that size, with a 413 that depends
on how many bytes of boundary the client happened to send. Hence two arguments:
`max_request_body_size=body_cap_for_upload(MAX_UPLOAD_SIZE)` is what the edge enforces,
`reported_body_limit=MAX_UPLOAD_SIZE` is what a 413 advertises.

The result is an outer bound for the edge, not a replacement for the service's exact check
on the file it extracted — that check is what a caller is told it exceeded, this one only
decides how much gets read before anyone can look. Advertising the transport cap sends a
client that trims to it just above the service's own limit, to be refused a second time
with a different `limit`. `reported_body_limit` defaults to the cap, correct for a service
that caps a body it does not otherwise check.

## Rate-limit ceilings

`RateLimiter.check` takes `is_service`, so ceilings are keyed by `(bucket, is_service)`.
A service token's quota covers the whole client; an exchanged token's covers one user of
that client. One ceiling for both would either starve a busy client or hand every user
of it the aggregate allowance.

`is_service` is passed in rather than computed from `subject == client_id` inside the
limiter: that equivalence is a fact about the token model, and it already has an owner
in `holahost-auth`.

## Answering an exception

```python
answers = ErrorAnswers({UploadTooLargeError: 413, InvalidPayloadError: 422, NotFoundError: 404})
answer = answers.platform_error(scope, error)   # .status, .content, .headers
```

A service never writes those lines — each binding does, from the `contract` the service
hands it. `contract` is the whole of what a service decides. Membership settles three
things at once: the status, whether the caller learns anything, and whether the identity
reaches the wire. Anything absent is answered `500 InternalError` with an empty body, which
keeps the published vocabulary closed while Python's exception space stays open.

Lookup walks the MRO, so an unlisted subclass answers as the published error it
specialises, with the **ancestor's** identity: its own name is in no schema.

Every refusal is logged, through `holahost_observability.log_event` — not a parameter,
because the line's shape is the platform's. On a 4xx the cause is already in the
envelope's `details`; on a 5xx the body deliberately carries nothing, so `error_reason`
on this line is the only place it survives.

A service adds its own fields to that line from two places, both declared in its log-field
allowlist: what the route knew before the use case ran (`add_log_fields(scope, ...)` — the
model a caller asked for), and what the error carries (`PlatformError.log_fields()` — attempts
made, a spend already charged). An out-of-contract `PlatformError` still reports its fields,
since its `500` body shows none of them. A service field named like a core one is dropped from
the line rather than allowed to fail the answer, and `add_log_fields` refuses one outright.

An error that owes a response header — `Retry-After` on a refusal whose end is known —
declares it in `PlatformError.headers()`; the answer carries it when the error is answered as
itself, and `send_platform_error` does the same for middleware, which is how the rate limiter's
`429` gets its header.

A `contract` with no `InvalidPayloadError` is refused when `ErrorAnswers` is built: a
framework's own validation can reject a request before any route runs — on a path or query
parameter, so a service with no request bodies is not exempt — and that is the error it is
answered with. A request refused as a whole, with no field to name — a body that is not
JSON — reports `details.field = "body"` under either stack.

## Which stack an image serves

`web_stack()` reads `WEB_STACK`, which a service's Dockerfile bakes into the image it built
for that stack; the service's `scripts/asgi.py` and `scripts/migrate.py` are its only
readers. There is no default: an image always carries the variable, and outside one whoever
starts the process names the stack. An unset variable and an unknown value are both
refused rather than guessed — a guess would be the platform preferring one of the two.

## Testing without a framework

`holahost_http.testing` is what this library's own tests, both bindings' and a service's
are written on, so that a test of the edge — or one that runs against both stacks — depends
on neither framework's test client:

```python
routes = JsonRoutes()

@routes.post("/things")
def create(scope: Scope, body: bytes) -> dict[str, int]:
    return {"read": len(body)}

response = AsgiClient(wrap_in_edge(routes, stack)).post("/things", json={})
```

`AsgiClient` drives any ASGI application — a FastAPI app, Django's, `JsonRoutes` — through
httpx's ASGI transport. An import contract keeps `testing` out of everything that serves.

## What is published, and what is not

`message` is on the wire and in **no** schema. It is for a person reading a log or a
response by hand; a consumer branches on `code` and composes what it shows from `details`.
Publishing it would invite exactly the parsing the contract says not to do.

The edge's own answers — `401`/`503` from `holahost-auth`, `429` and the transport `413`
from here — are described in no service's document either. They are identical behind every
service, and restating one fact in N documents makes it N facts that drift.
