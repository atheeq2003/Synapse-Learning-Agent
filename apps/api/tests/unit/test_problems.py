"""Contract test: every kind of error leaves the API as the same problem+json shape."""

import json
from typing import Any, ClassVar

import pytest
import sentry_sdk
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response

from synapse.errors import DomainError, NotFoundError
from synapse.http.app import create_app
from synapse.http.problems import PROBLEM_MEDIA_TYPE, STATUS_BY_CODE, Problem
from synapse.platform.settings import load_settings
from synapse.platform.telemetry.errors import configure_sentry
from tests.telemetry import DSN, FakeTransport, LogCapture

pytestmark = pytest.mark.usefixtures("env")

REQUEST_ID = "req-problem-1"
FIELDS = {"type", "title", "status", "detail", "request_id", "code"}


class UnmappedError(DomainError):
    code: ClassVar[str] = "canary_unmapped"
    detail: ClassVar[str] = "canary detail"


def app_with_test_routes() -> FastAPI:
    app = create_app()

    @app.get("/v1/test/number")
    async def number(n: int) -> dict[str, int]:
        return {"n": n}

    @app.get("/v1/test/missing")
    async def missing() -> None:
        raise NotFoundError

    @app.get("/v1/test/unmapped")
    async def unmapped() -> None:
        raise UnmappedError

    @app.get("/v1/test/boom")
    async def boom() -> None:
        raise RuntimeError("secret")

    return app


def call(method: str, path: str, *, request_id: str | None = REQUEST_ID) -> Response:
    headers = {"X-Request-ID": request_id} if request_id else {}
    with TestClient(app_with_test_routes(), raise_server_exceptions=False) as client:
        return client.request(method, path, headers=headers)


def problem(response: Response, status: int, code: str) -> dict[str, Any]:
    """Check the shared shape and return the body."""
    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body: dict[str, Any] = response.json()
    assert body.keys() - {"errors"} == FIELDS
    assert body["type"] == f"urn:synapse:problem:{code}"
    assert body["code"] == code
    assert body["status"] == status
    assert body["title"]
    assert body["detail"]
    assert body["request_id"] == response.headers["X-Request-ID"]
    Problem.model_validate(body)
    return body


def test_matrix_unknown_path(logs: LogCapture) -> None:
    body = problem(call("GET", "/v1/nope"), 404, "not_found")
    assert body["request_id"] == REQUEST_ID
    assert body["title"] == "Not Found"
    assert "errors" not in body


def test_new_request_id_is_in_the_body_too() -> None:
    response = call("GET", "/v1/nope", request_id=None)
    body = problem(response, 404, "not_found")
    assert len(body["request_id"]) == 32


def test_matrix_wrong_method_keeps_the_allow_header() -> None:
    response = call("POST", "/v1/instance")
    problem(response, 405, "method_not_allowed")
    assert response.headers["Allow"] == "GET"


def test_matrix_bad_input_lists_locations_without_input() -> None:
    response = call("GET", "/v1/test/number?n=canary")
    body = problem(response, 422, "validation_failed")
    assert body["errors"] == [{"loc": ["query", "n"], "type": "int_parsing"}]
    assert "canary" not in response.text


def test_missing_input_is_a_validation_problem() -> None:
    body = problem(call("GET", "/v1/test/number"), 422, "validation_failed")
    assert body["errors"] == [{"loc": ["query", "n"], "type": "missing"}]


def test_matrix_domain_error_uses_its_status_code_and_detail() -> None:
    body = problem(call("GET", "/v1/test/missing"), 404, "not_found")
    assert body["detail"] == NotFoundError.detail


def test_unmapped_domain_error_is_an_internal_error(logs: LogCapture) -> None:
    response = call("GET", "/v1/test/unmapped")
    body = problem(response, 500, "internal_error")
    assert "canary" not in response.text
    assert body["detail"] == problem(call("GET", "/v1/test/boom"), 500, "internal_error")["detail"]
    (line,) = logs.events("problem_code_unmapped")
    assert line["code"] == "canary_unmapped"


def test_other_http_errors_get_a_code_from_their_status() -> None:
    app = create_app()

    @app.get("/v1/test/teapot")
    async def teapot() -> None:
        from fastapi import HTTPException

        raise HTTPException(418, detail="canary")

    with TestClient(app) as client:
        response = client.get("/v1/test/teapot")
    body = problem(response, 418, "i_m_a_teapot")
    assert "canary" not in response.text
    assert body["detail"] == "I'm a Teapot"


@pytest.fixture
def sentry(env: pytest.MonkeyPatch) -> Any:
    env.setenv("SENTRY_DSN", DSN)
    transport = FakeTransport()
    assert configure_sentry(load_settings(), transport)
    yield transport
    sentry_sdk.get_client().close()
    env.delenv("SENTRY_DSN")
    sentry_sdk.init()


def test_matrix_unhandled_error_hides_its_text_but_is_logged_and_reported(
    logs: LogCapture, sentry: FakeTransport
) -> None:
    response = call("GET", "/v1/test/boom")
    sentry_sdk.flush()
    problem(response, 500, "internal_error")
    assert "secret" not in response.text
    (line,) = logs.events("http_request")
    assert (line["status"], line["error"]) == (500, "RuntimeError")
    (event,) = sentry.events
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    assert event["tags"]["request_id"] == REQUEST_ID


def test_unmapped_domain_error_reaches_sentry(sentry: FakeTransport) -> None:
    response = call("GET", "/v1/test/unmapped")
    sentry_sdk.flush()
    problem(response, 500, "internal_error")
    (event,) = sentry.events
    assert event["exception"]["values"][-1]["type"] == "UnmappedError"
    assert event["tags"]["request_id"] == REQUEST_ID


def test_problem_bodies_are_plain_json() -> None:
    response = call("GET", "/v1/nope")
    assert json.loads(response.content) == response.json()


def test_domain_error_message_is_its_fixed_detail() -> None:
    assert str(NotFoundError()) == NotFoundError.detail
    assert STATUS_BY_CODE[NotFoundError.code] == 404
