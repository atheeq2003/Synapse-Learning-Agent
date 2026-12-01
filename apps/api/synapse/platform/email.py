"""Outgoing email: the `Mailer` protocol, the Resend adapter and a fake for tests.

Messages are plain text built from fixed templates by the module that sends them. Send failures
are reported without the address or the provider's response, which can quote it.
"""

from dataclasses import dataclass
from typing import Final, Protocol

import httpx
import structlog
from opentelemetry import trace
from opentelemetry.trace import StatusCode

from synapse.platform.telemetry import report_exception

RESEND_BASE_URL: Final = "https://api.resend.com"
SEND_TIMEOUT_SECONDS: Final = 10.0

log = structlog.get_logger("synapse.email")
tracer = trace.get_tracer("synapse.email")


@dataclass(frozen=True, slots=True)
class EmailMessage:
    to: str
    subject: str
    text: str


class EmailSendError(Exception):
    """The provider did not accept a message. The text never holds the address or a body."""


class Mailer(Protocol):
    async def send(self, message: EmailMessage) -> None: ...

    async def aclose(self) -> None: ...


class ResendMailer:
    """Sends through the Resend HTTP API (`POST /emails`)."""

    def __init__(
        self,
        api_key: str,
        sender: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str = RESEND_BASE_URL,
    ) -> None:
        self._sender = sender
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=SEND_TIMEOUT_SECONDS,
            transport=transport,
        )

    async def send(self, message: EmailMessage) -> None:
        payload = {
            "from": self._sender,
            "to": [message.to],
            "subject": message.subject,
            "text": message.text,
        }
        try:
            response = await self._client.post("/emails", json=payload)
            status = response.status_code
        except httpx.HTTPError as error:
            failure = type(error).__name__
        else:
            if 200 <= status < 300:
                return
            failure = f"status {status}"
        # Raised outside the except block so the httpx error, which may quote the request, is
        # not chained.
        raise EmailSendError(f"Resend did not accept the message ({failure}).")

    async def aclose(self) -> None:
        await self._client.aclose()


class FakeMailer:
    """Keeps messages in memory. For tests and local runs."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.messages.append(message)

    async def aclose(self) -> None:
        return None


async def send_quietly(mailer: Mailer | None, message: EmailMessage | None) -> None:
    """Send after the transaction has committed. A failure is logged and reported, not raised,
    so the response a client gets never depends on whether mail went out."""
    if mailer is None or message is None:
        return
    # The span records only the outcome: no address, subject or provider text.
    with tracer.start_as_current_span("email.send", record_exception=False) as span:
        try:
            await mailer.send(message)
        except Exception as error:  # any failure: the caller has already answered
            span.set_attribute("email.outcome", "failed")
            span.set_status(StatusCode.ERROR)
            log.error("email_send_failed", error_type=type(error).__name__)
            report_exception(error)
        else:
            span.set_attribute("email.outcome", "sent")
