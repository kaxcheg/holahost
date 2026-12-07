"""holahost-http: the HTTP edge every Holahost service shares, whichever web stack serves it.

Two halves, both of them things a service cannot get right on its own from inside a
framework's request cycle, and neither of them any framework's:

* the checks that must happen *before* a request reaches a route — request id, body size,
  authentication's slot, rate limit — and the envelope they answer with, as ASGI middleware;
* the rules by which an exception becomes that envelope once a route has raised.

Nothing here imports a web framework. What binds these to one lives in that stack's own
library — ``holahost_fastapi`` and ``holahost_django`` — and a service's image carries only
the one it serves. What stays with the service is its vocabulary: which errors exist, what
status each answers with, and what its ``details`` carry.
"""

from holahost_http.asgi import (
    ASGIApp,
    Message,
    Middleware,
    Receive,
    Scope,
    Send,
    request_header,
    request_state,
    send_json,
    set_response_header,
)
from holahost_http.body_limit import (
    MULTIPART_OVERHEAD_ALLOWANCE,
    BodySizeLimitMiddleware,
    body_cap_for_upload,
)
from holahost_http.edge_stack import edge_stack, wrap_in_edge
from holahost_http.error_answers import ErrorAnswer, ErrorAnswers, ErrorContract
from holahost_http.errors import (
    INTERNAL_ERROR_CODE,
    InvalidPayloadError,
    MalformedRequestError,
    NotFoundError,
    PayloadTooLargeError,
    PlatformError,
    RateLimitExceededError,
    RejectionLogger,
    error_envelope,
    send_platform_error,
)
from holahost_http.in_memory_rate_limiter import (
    DEFAULT_MAX_TRACKED_KEYS,
    InMemoryRateLimiter,
)
from holahost_http.observability import add_log_fields, log_completion, log_rejection
from holahost_http.rate_limit import CallerIdentity, RateLimiter, RateLimitMiddleware
from holahost_http.request_id import REQUEST_ID_HEADER, RequestIdMiddleware
from holahost_http.web_stack import WEB_STACK_VARIABLE, WebStack, web_stack

__all__ = [
    "DEFAULT_MAX_TRACKED_KEYS",
    "INTERNAL_ERROR_CODE",
    "MULTIPART_OVERHEAD_ALLOWANCE",
    "REQUEST_ID_HEADER",
    "WEB_STACK_VARIABLE",
    "ASGIApp",
    "BodySizeLimitMiddleware",
    "CallerIdentity",
    "ErrorAnswer",
    "ErrorAnswers",
    "ErrorContract",
    "InMemoryRateLimiter",
    "InvalidPayloadError",
    "MalformedRequestError",
    "Message",
    "Middleware",
    "NotFoundError",
    "PayloadTooLargeError",
    "PlatformError",
    "RateLimitExceededError",
    "RateLimitMiddleware",
    "RateLimiter",
    "Receive",
    "RejectionLogger",
    "RequestIdMiddleware",
    "Scope",
    "Send",
    "WebStack",
    "add_log_fields",
    "body_cap_for_upload",
    "edge_stack",
    "error_envelope",
    "log_completion",
    "log_rejection",
    "request_header",
    "request_state",
    "send_json",
    "send_platform_error",
    "set_response_header",
    "web_stack",
    "wrap_in_edge",
]
