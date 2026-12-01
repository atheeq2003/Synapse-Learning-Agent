"""A scripted session through the real app: no canary may reach logs, spans or error reports."""

import json
import uuid

import pytest
import sentry_sdk
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.http.app import create_app
from synapse.platform.settings import load_settings
from synapse.platform.telemetry import bind_user
from synapse.platform.telemetry.errors import configure_sentry
from tests.telemetry import DSN, NINE_FIELDS, FakeTransport, LogCapture

USER_ID = uuid.UUID("0f0e0d0c-0b0a-4908-8706-050403020100")
CANARIES = {
    "email": "learner.canary@example.com",
    "password": "pw-canary-hunter2",  # gitleaks:allow (fake canary)
    "token": "tok-canary-7f3a",
    "message text": "why does my canary gradient vanish",
    "query token": "qtok-canary-91b2",  # gitleaks:allow (fake canary)
    "user id": str(USER_ID),
    "user id hex": USER_ID.hex,
}

log = structlog.get_logger("tests.privacy")


def session_app() -> FastAPI:
    app = create_app()

    @app.post("/concepts/{concept_id}/chat")
    async def chat(concept_id: str) -> dict[str, str]:
        bind_user(USER_ID)
        log.info(
            "chat_turn",
            note=f"from {CANARIES['email']}",
            password=CANARIES["password"],
            session_token=CANARIES["token"],
            content=CANARIES["message text"],
            nested={"api_key": CANARIES["token"], "prompt": [CANARIES["message text"]]},
        )
        return {"ok": "yes"}

    @app.get("/concepts/{concept_id}/boom")
    async def boom(concept_id: str) -> None:
        bind_user(USER_ID)
        raise RuntimeError("boom")  # exception text goes to Sentry by design; keep it generic

    return app


def test_scripted_session_leaks_no_canary(
    env: pytest.MonkeyPatch, spans: InMemorySpanExporter
) -> None:
    env.setenv("SENTRY_DSN", DSN)
    settings = load_settings()
    logs = LogCapture(settings)
    transport = FakeTransport()
    configure_sentry(settings, transport)
    try:
        with TestClient(session_app(), raise_server_exceptions=False) as client:
            client.cookies.set("session", CANARIES["token"])
            responses = [
                client.get("/livez", headers={"X-Request-ID": "session-req-001"}),
                client.post(
                    f"/concepts/c1/chat?token={CANARIES['query token']}",
                    json={"message": CANARIES["message text"]},
                    headers={"Authorization": f"Bearer {CANARIES['token']}"},
                ),
                client.get(
                    f"/concepts/c1/boom?email={CANARIES['email']}",
                    headers={"X-Request-ID": "x"},
                ),
            ]
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        env.delenv("SENTRY_DSN")
        sentry_sdk.init()

    assert [response.status_code for response in responses] == [200, 200, 500]
    request_ids = [response.headers["X-Request-ID"] for response in responses]
    assert request_ids[0] == "session-req-001"
    assert len(set(request_ids)) == 3

    lines = logs.lines()
    requests = [line for line in lines if line["event"] == "http_request"]
    assert [line["request_id"] for line in requests] == request_ids
    assert all(line.keys() >= NINE_FIELDS for line in lines)
    assert all(line["trace_id"] and line["span_id"] for line in requests)
    chat_turn = next(line for line in lines if line["event"] == "chat_turn")
    assert chat_turn["user_ref"] is not None
    assert chat_turn["note"] == "from [email]"
    assert len(transport.events) == 1

    finished = spans.get_finished_spans()
    assert finished
    places = {
        "logs": logs.text,
        "spans": "\n".join(span.to_json() for span in finished),
        "sentry": json.dumps(transport.events, default=str),
    }
    leaks = [
        f"{name} in {place}"
        for name, canary in CANARIES.items()
        for place, text in places.items()
        if canary in text
    ]
    assert leaks == []
