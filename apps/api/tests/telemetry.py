"""Test helpers for the process-wide telemetry: captured log lines and finished spans."""

import io
import json
from typing import Any

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from synapse.platform.settings import Settings
from synapse.platform.telemetry import configure_telemetry
from synapse.platform.telemetry.logs import configure_logging
from synapse.platform.telemetry.tracing import configure_tracing

DSN = "https://public-key@sentry.invalid/1"


class FakeTransport(Transport):
    """Keeps events in memory instead of sending them."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        event = envelope.get_event()
        if event is not None:
            self.events.append(dict(event))


NINE_FIELDS = {
    "ts",
    "level",
    "event",
    "service",
    "release",
    "request_id",
    "trace_id",
    "span_id",
    "user_ref",
}

# The tracer provider is one per process and keeps its processors, so attach one exporter once.
_memory: list[InMemorySpanExporter] = []


def memory_spans(settings: Settings) -> InMemorySpanExporter:
    """The in-memory exporter on the process's tracer provider, emptied."""
    configure_telemetry(settings)
    if not _memory:
        exporter = InMemorySpanExporter()
        configure_tracing(settings, exporter)
        _memory.append(exporter)
    _memory[0].clear()
    return _memory[0]


class LogCapture:
    def __init__(self, settings: Settings) -> None:
        configure_telemetry(settings)
        self.buffer = io.StringIO()
        configure_logging(settings, self.buffer)

    @property
    def text(self) -> str:
        return self.buffer.getvalue()

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.text.splitlines()]

    def events(self, event: str) -> list[dict[str, Any]]:
        return [line for line in self.lines() if line["event"] == event]
