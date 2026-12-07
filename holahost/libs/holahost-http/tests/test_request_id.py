from holahost_http.asgi import ASGIApp, Middleware, Receive, Scope, Send
from holahost_http.edge_stack import wrap_in_edge
from holahost_http.errors import PlatformError, RejectionLogger
from holahost_http.request_id import RequestIdMiddleware
from holahost_http.testing import AsgiClient, JsonRoutes


def _routes() -> JsonRoutes:
    routes = JsonRoutes()

    @routes.get("/echo")
    def echo(scope: Scope, body: bytes) -> dict[str, object]:
        return {
            "request_id": scope["state"]["request_id"],
            "timed": scope["state"]["start_time"] > 0,
        }

    @routes.get("/health")
    def health(scope: Scope, body: bytes) -> dict[str, str]:
        return {"status": "ok"}

    return routes


def build_app() -> ASGIApp:
    return wrap_in_edge(_routes(), [Middleware(RequestIdMiddleware)])


def test_header_is_recorded_and_echoed_back() -> None:
    response = AsgiClient(build_app()).get("/echo", headers={"X-Request-ID": "abc-123"})
    assert response.json() == {"request_id": "abc-123", "timed": True}
    assert response.headers["X-Request-ID"] == "abc-123"


def test_absence_is_recorded_and_never_synthesized() -> None:
    """A service does not compensate for a missing perimeter by inventing one."""
    response = AsgiClient(build_app()).get("/echo")
    assert response.json() == {"request_id": None, "timed": True}
    assert "X-Request-ID" not in response.headers


def test_a_blank_header_is_recorded_as_an_absence() -> None:
    """`X-Request-ID:` with no value is not an id — it is the absence, spelled longer."""
    response = AsgiClient(build_app()).get("/echo", headers={"X-Request-ID": ""})
    assert response.json() == {"request_id": None, "timed": True}
    assert "X-Request-ID" not in response.headers


def test_a_whitespace_only_header_is_recorded_as_an_absence() -> None:
    response = AsgiClient(build_app()).get("/echo", headers={"X-Request-ID": "   "})
    assert response.json()["request_id"] is None


def test_surrounding_whitespace_is_not_part_of_the_id() -> None:
    response = AsgiClient(build_app()).get("/echo", headers={"X-Request-ID": " abc-123 "})
    assert response.json()["request_id"] == "abc-123"
    assert response.headers["X-Request-ID"] == "abc-123"


def test_header_is_matched_case_insensitively() -> None:
    response = AsgiClient(build_app()).get("/echo", headers={"x-request-id": "lower"})
    assert response.json()["request_id"] == "lower"


def test_the_echo_replaces_a_header_the_application_set_itself() -> None:
    """One request id per response: what the caller sent, not what a route made up."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        headers = [(b"X-Request-ID", b"from-the-route"), (b"content-length", b"0")]
        await send({"type": "http.response.start", "status": 204, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    wrapped = wrap_in_edge(app, [Middleware(RequestIdMiddleware)])
    response = AsgiClient(wrapped).get("/echo", headers={"X-Request-ID": "abc-123"})
    assert response.headers.get_list("X-Request-ID") == ["abc-123"]


class MalformedRequestError(PlatformError):
    """Stands in for a consuming service's own "you sent a bad request" error.

    Declares no `code`, like the real thing: the identity is this class's own name.
    """

    def __init__(self, field: str) -> None:
        super().__init__(f"invalid payload: {field}")
        self.field = field

    def details_dict(self) -> dict[str, object]:
        return {"field": self.field}


def build_guarded_app(on_rejected: RejectionLogger | None = None, status: int = 422) -> ASGIApp:
    return wrap_in_edge(
        _routes(),
        [
            Middleware(
                RequestIdMiddleware,
                missing_header_error=MalformedRequestError("X-Request-ID"),
                status=status,
                exempt_paths=("/health",),
                on_rejected=on_rejected,
            )
        ],
    )


class TestRequiredHeader:
    def test_present_header_reaches_the_route(self) -> None:
        response = AsgiClient(build_guarded_app()).get("/echo", headers={"X-Request-ID": "abc-123"})
        assert response.status_code == 200

    def test_missing_header_is_answered_with_the_service_own_error(self) -> None:
        """The library owns the rule; the code and details come from the caller."""
        response = AsgiClient(build_guarded_app()).get("/echo")
        assert response.status_code == 422
        assert response.json()["error"] == {
            "code": "MalformedRequestError",
            "message": "invalid payload: X-Request-ID",
            "details": {"field": "X-Request-ID"},
        }

    def test_a_blank_header_is_refused_like_an_absent_one(self) -> None:
        # A presence-only gate lets an empty value through: satisfied, correlation key gone.
        response = AsgiClient(build_guarded_app()).get("/echo", headers={"X-Request-ID": ""})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "MalformedRequestError"

    def test_a_whitespace_only_header_is_refused_too(self) -> None:
        response = AsgiClient(build_guarded_app()).get("/echo", headers={"X-Request-ID": " "})
        assert response.status_code == 422

    def test_the_log_separates_a_blank_header_from_a_missing_one(self) -> None:
        """Different faults — a proxy setting the header from an unset variable, versus a
        caller that never had one — and the mute body cannot tell them apart."""
        recorded: list[tuple[str, str | None]] = []

        def on_rejected(scope: Scope, *, outcome: str, detail: str | None = None) -> None:
            recorded.append((outcome, detail))

        client = AsgiClient(build_guarded_app(on_rejected=on_rejected))
        client.get("/echo", headers={"X-Request-ID": ""})
        client.get("/echo")

        assert recorded == [
            ("MalformedRequestError", "blank x-request-id"),
            ("MalformedRequestError", "missing x-request-id"),
        ]

    def test_exempt_path_is_served_without_the_header(self) -> None:
        assert AsgiClient(build_guarded_app()).get("/health").status_code == 200

    def test_rejection_is_reported_to_the_logger(self) -> None:
        """Which header was missing reaches the log even when the body stays mute."""
        recorded: list[tuple[str, str | None]] = []

        def on_rejected(scope: Scope, *, outcome: str, detail: str | None = None) -> None:
            recorded.append((outcome, detail))

        AsgiClient(build_guarded_app(on_rejected=on_rejected)).get("/echo")
        assert recorded == [("MalformedRequestError", "missing x-request-id")]

    def test_status_is_the_caller_choice(self) -> None:
        assert AsgiClient(build_guarded_app(status=400)).get("/echo").status_code == 400

    def test_no_error_means_observe_only(self) -> None:
        """The default: record the absence, never turn it into a rejection."""
        assert AsgiClient(build_app()).get("/echo").status_code == 200

    def test_exempt_path_still_echoes_a_header_that_did_arrive(self) -> None:
        """Exemption is from the requirement, not from the observation."""
        response = AsgiClient(build_guarded_app()).get(
            "/health", headers={"X-Request-ID": "probe-1"}
        )
        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == "probe-1"
