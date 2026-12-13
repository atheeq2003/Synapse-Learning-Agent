import pytest
from fastapi.testclient import TestClient

from synapse.http.app import create_app
from synapse.platform.settings import load_settings

WEB = "https://app.synapse.test"


def client(env: pytest.MonkeyPatch, web: str | None) -> TestClient:
    if web is not None:
        env.setenv("WEB_BASE_URL", web)
    return TestClient(create_app(load_settings()))


def preflight(test_client: TestClient, origin: str, headers: str) -> dict[str, str]:
    response = test_client.options(
        "/v1/instance",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": headers,
        },
    )
    return {**response.headers, "status": str(response.status_code)}


def test_web_origin_may_send_credentials_and_the_trace_headers(env: pytest.MonkeyPatch) -> None:
    answer = preflight(
        client(env, WEB + "/"), WEB, "traceparent,baggage,sentry-trace,x-request-id,x-synapse-csrf"
    )
    assert answer["status"] == "200"
    assert answer["access-control-allow-origin"] == WEB
    assert answer["access-control-allow-credentials"] == "true"
    allowed = answer["access-control-allow-headers"].lower()
    for name in ("traceparent", "baggage", "sentry-trace", "x-request-id", "x-synapse-csrf"):
        assert name in allowed


def test_web_origin_may_resume_the_map_stream_with_last_event_id(env: pytest.MonkeyPatch) -> None:
    answer = preflight(client(env, WEB), WEB, "last-event-id")
    assert answer["status"] == "200"
    assert "last-event-id" in answer["access-control-allow-headers"].lower()


def test_another_origin_gets_no_allowance(env: pytest.MonkeyPatch) -> None:
    answer = preflight(client(env, WEB), "https://evil.test", "x-synapse-csrf")
    assert "access-control-allow-origin" not in answer
    assert answer["status"] == "400"


def test_a_plain_response_carries_the_allowance_only_for_the_web_origin(
    env: pytest.MonkeyPatch,
) -> None:
    with client(env, WEB) as test_client:  # the lifespan sets up the rate limiter the probe uses
        ok = test_client.get("/livez", headers={"Origin": WEB})
        assert ok.headers["access-control-allow-origin"] == WEB
        exposed = ok.headers["access-control-expose-headers"].lower()
        assert "x-request-id" in exposed
        assert "retry-after" in exposed
        other = test_client.get("/livez", headers={"Origin": "https://evil.test"})
        assert "access-control-allow-origin" not in other.headers


def test_without_a_web_address_no_origin_is_allowed(env: pytest.MonkeyPatch) -> None:
    with client(env, None) as test_client:
        answer = test_client.get("/livez", headers={"Origin": WEB})
    assert "access-control-allow-origin" not in answer.headers
