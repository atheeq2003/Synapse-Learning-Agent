import asyncio
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from synapse.http.app import create_app
from synapse.http.middleware import RequestContextMiddleware, _route_template, request_id_from
from tests.telemetry import NINE_FIELDS, LogCapture

NEW_ID = re.compile(r"[0-9a-f]{32}")


def app_with_test_routes() -> FastAPI:
    app = create_app()

    @app.get("/items/{item_id}")
    async def item(item_id: str) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    return app


def get(path: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    with TestClient(app_with_test_routes(), raise_server_exceptions=False) as client:
        response = client.get(path, headers=headers)
    return response.status_code, response.headers["X-Request-ID"]


def test_matrix_new_request_id(logs: LogCapture) -> None:
    status, request_id = get("/livez")
    assert status == 200
    assert NEW_ID.fullmatch(request_id)
    (line,) = logs.events("http_request")
    assert line["request_id"] == request_id


def test_matrix_valid_client_id_is_echoed(logs: LogCapture) -> None:
    assert get("/livez", {"X-Request-ID": "abc-12345"}) == (200, "abc-12345")
    assert logs.events("http_request")[0]["request_id"] == "abc-12345"


@pytest.mark.parametrize("bad", ["x", "abc 12345", "abc/12345", "a" * 65, "abc12345;"])
def test_matrix_bad_client_id_is_replaced(logs: LogCapture, bad: str) -> None:
    _, request_id = get("/livez", {"X-Request-ID": bad})
    assert NEW_ID.fullmatch(request_id)
    assert logs.events("http_request")[0]["request_id"] == request_id


@pytest.mark.parametrize(
    "bad", [b"abc\n12345", b"abc\r\n12345678", b"\x00" * 10, b"abc\xc3\xa912345"]
)
def test_control_characters_are_rejected(bad: bytes) -> None:
    scope = {"type": "http", "headers": [(b"x-request-id", bad)]}
    assert NEW_ID.fullmatch(request_id_from(scope))


def test_limits_are_inclusive() -> None:
    for good in ("a" * 8, "A" * 64, "a.b_c-1.2"):
        assert request_id_from({"headers": [(b"X-Request-ID", good.encode())]}) == good


def test_http_request_line_has_the_route_template_only(logs: LogCapture) -> None:
    status, _ = get("/items/canary-42?q=canary")
    assert status == 200
    (line,) = logs.events("http_request")
    assert line.keys() >= NINE_FIELDS
    assert line["level"] == "info"
    assert line["method"] == "GET"
    assert line["route"] == "/items/{item_id}"
    assert line["status"] == 200
    assert isinstance(line["duration_ms"], float)
    assert "canary" not in logs.text


def test_unmatched_path_has_no_route(logs: LogCapture) -> None:
    status, request_id = get("/canary-path")
    assert status == 404
    assert NEW_ID.fullmatch(request_id)
    (line,) = logs.events("http_request")
    assert line["route"] is None
    assert line["status"] == 404
    assert "canary" not in logs.text


def test_matrix_500_still_carries_the_request_id(logs: LogCapture) -> None:
    status, request_id = get("/boom", {"X-Request-ID": "req-500-abc"})
    assert (status, request_id) == (500, "req-500-abc")
    (line,) = logs.events("http_request")
    assert line["status"] == 500
    assert line["level"] == "error"  # still written with LOG_LEVEL=WARNING
    assert line["error"] == "RuntimeError"
    assert line["route"] == "/boom"


def test_client_disconnect_is_logged_as_499_not_500(logs: LogCapture) -> None:
    async def disconnected(scope: Scope, receive: Receive, send: Send) -> None:
        raise asyncio.CancelledError

    async def nothing() -> Message:
        return {"type": "http.disconnect"}

    async def ignore(message: Message) -> None:
        pass

    scope: Scope = {"type": "http", "method": "GET", "headers": []}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(RequestContextMiddleware(disconnected)(scope, nothing, ignore))
    (line,) = logs.events("http_request")
    assert line["status"] == 499
    assert line["level"] == "info"
    assert line["error"] == "CancelledError"


def test_error_after_response_started_keeps_its_status(logs: LogCapture) -> None:
    app = create_app()

    async def stream_then_fail(scope: object, receive: object, send: object) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})  # type: ignore[operator]
        raise RuntimeError("late")

    app.mount("/late", stream_then_fail)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/late/")
    assert response.status_code == 200
    assert "X-Request-ID" in response.headers
    (line,) = logs.events("http_request")
    assert line["error"] == "RuntimeError"


def test_each_request_starts_with_a_fresh_context(logs: LogCapture) -> None:
    with TestClient(app_with_test_routes()) as client:
        first = client.get("/livez").headers["X-Request-ID"]
        second = client.get("/livez").headers["X-Request-ID"]
    assert first != second
    assert [line["request_id"] for line in logs.events("http_request")] == [first, second]


def test_route_template_without_the_app_uses_the_route_path() -> None:
    route = Route("/items/{item_id}", PlainTextResponse("ok"))
    assert _route_template({"route": route}) == "/items/{item_id}"
    assert _route_template({"route": object()}) is None
    assert _route_template({}) is None


def test_v1_answers_are_never_stored(env: pytest.MonkeyPatch) -> None:
    with TestClient(app_with_test_routes()) as client:
        ok = client.get("/v1/instance")
        missing = client.get("/v1/no-such-route")
        unauthenticated = client.get("/v1/me")
    for response in (ok, missing, unauthenticated):
        assert response.headers["Cache-Control"] == "no-store"
    assert (ok.status_code, missing.status_code, unauthenticated.status_code) == (200, 404, 401)


def test_paths_outside_v1_are_left_alone(env: pytest.MonkeyPatch) -> None:
    with TestClient(app_with_test_routes()) as client:
        assert "Cache-Control" not in client.get("/livez").headers
        assert "Cache-Control" not in client.get("/items/1").headers


def test_a_route_may_set_its_own_cache_control(env: pytest.MonkeyPatch) -> None:
    app = app_with_test_routes()

    @app.get("/v1/cached")
    async def cached() -> PlainTextResponse:
        return PlainTextResponse("x", headers={"Cache-Control": "private, max-age=5"})

    with TestClient(app) as client:
        assert client.get("/v1/cached").headers["Cache-Control"] == "private, max-age=5"


def test_every_response_carries_the_security_headers(logs: LogCapture) -> None:
    with TestClient(app_with_test_routes(), raise_server_exceptions=False) as client:
        for path in ("/livez", "/v1/me", "/nowhere"):
            response = client.get(path)
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["X-Frame-Options"] == "DENY"
            assert response.headers["Referrer-Policy"] == "no-referrer"
