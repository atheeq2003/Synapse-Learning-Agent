"""What every adapter takes and gives back. Adapters hold no policy: no budgets, no tracing."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class LlmRequest:
    model: str
    system: str | None
    messages: tuple[Message, ...]
    max_tokens: int
    prompt_id: str


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage


@dataclass(frozen=True)
class Chunk:
    """A piece of streamed text; the last chunk has no text and carries the final usage."""

    text: str = ""
    usage: Usage | None = None


class Adapter(Protocol):
    """A provider behind the gateway. Failures are `LlmProviderError` with a fixed reason."""

    async def complete(self, request: LlmRequest) -> Completion: ...

    def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]: ...
