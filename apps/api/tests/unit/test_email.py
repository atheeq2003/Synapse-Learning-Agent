import asyncio
import json
import traceback

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.http.app import create_app
from synapse.platform import email
from synapse.platform.email import (
    EmailMessage,
    EmailSendError,
    FakeMailer,
    ResendMailer,
    send_quietly,
)
from tests.telemetry import LogCapture
from tests.unit.conftest import EMAIL_ENV

MESSAGE = EmailMessage(to="canary@example.com", subject="Hello", text="Body text")


def mailer(handler: httpx.MockTransport) -> ResendMailer:
    return ResendMailer("re_canary_key", "Synapse <no-reply@synapse.test>", transport=handler)


def test_resend_request_shape() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "email-id"})

    async def run() -> None:
        resend = mailer(httpx.MockTransport(handle))
        await resend.send(MESSAGE)
        await resend.aclose()

    asyncio.run(run())
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer re_canary_key"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "from": "Synapse <no-reply@synapse.test>",
        "to": ["canary@example.com"],
        "subject": "Hello",
        "text": "Body text",
    }


@pytest.mark.parametrize("status", [400, 401, 422, 429, 500])
def test_rejected_message_raises_without_address_or_body(status: int) -> None:
    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"message": "bad canary@example.com"})

    with pytest.raises(EmailSendError) as caught:
        asyncio.run(mailer(httpx.MockTransport(handle)).send(MESSAGE))
    assert str(caught.value) == f"Resend did not accept the message (status {status})."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_transport_error_raises_without_the_request() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot reach canary", request=request)

    with pytest.raises(EmailSendError) as caught:
        asyncio.run(mailer(httpx.MockTransport(handle)).send(MESSAGE))
    assert str(caught.value) == "Resend did not accept the message (ConnectError)."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_fake_mailer_records_messages() -> None:
    fake = FakeMailer()
    asyncio.run(fake.send(MESSAGE))
    asyncio.run(fake.aclose())
    assert fake.messages == [MESSAGE]


def test_send_quietly_sends() -> None:
    fake = FakeMailer()
    asyncio.run(send_quietly(fake, MESSAGE))
    assert fake.messages == [MESSAGE]


def test_send_quietly_skips_when_nothing_to_send() -> None:
    fake = FakeMailer()
    asyncio.run(send_quietly(fake, None))
    asyncio.run(send_quietly(None, MESSAGE))
    assert fake.messages == []


class BrokenMailer(FakeMailer):
    async def send(self, message: EmailMessage) -> None:
        raise EmailSendError("Resend did not accept the message (status 500).")


def test_send_failure_is_logged_and_reported_not_raised(
    logs: LogCapture, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported: list[BaseException] = []
    monkeypatch.setattr(email, "report_exception", reported.append)
    asyncio.run(send_quietly(BrokenMailer(), MESSAGE))
    (line,) = logs.events("email_send_failed")
    assert line["level"] == "error"
    assert line["error_type"] == "EmailSendError"
    assert [type(error) for error in reported] == [EmailSendError]
    assert "canary" not in logs.text


def test_app_has_no_mailer_when_email_is_off(env: pytest.MonkeyPatch) -> None:
    with TestClient(create_app()) as client:
        assert client.app.state.mailer is None  # type: ignore[attr-defined]


def test_app_has_no_mailer_when_email_is_off_even_if_configured(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("FEATURE_EMAIL", "false")
    for name, value in EMAIL_ENV.items():
        env.setenv(name, value)
    with TestClient(create_app()) as client:
        assert client.app.state.mailer is None  # type: ignore[attr-defined]


def test_app_uses_resend_when_email_is_on(env: pytest.MonkeyPatch) -> None:
    env.setenv("FEATURE_EMAIL", "true")
    for name, value in EMAIL_ENV.items():
        env.setenv(name, value)
    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.mailer, ResendMailer)  # type: ignore[attr-defined]


@pytest.mark.parametrize(("mailer", "outcome"), [(FakeMailer, "sent"), (BrokenMailer, "failed")])
def test_send_has_a_span_with_only_the_outcome(
    spans: InMemorySpanExporter, mailer: type[FakeMailer], outcome: str
) -> None:
    asyncio.run(send_quietly(mailer(), MESSAGE))
    (span,) = [span for span in spans.get_finished_spans() if span.name == "email.send"]
    assert dict(span.attributes or {}) == {"email.outcome": outcome}
    assert span.events == ()
    assert "canary" not in str(span.to_json())
