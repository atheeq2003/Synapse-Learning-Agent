"""What every adapter takes and gives back. Adapters hold no policy: no budgets, no tracing."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Literal, Protocol

from synapse.platform.llm.steps import StepOutcome, ToolSpec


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
    # The closed tool list of a tool step; empty for every other call.
    tools: tuple[ToolSpec, ...] = field(default=())


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage


@dataclass(frozen=True)
class StepCompletion:
    """A tool step's answer: one tool call or a final answer, and what it cost to produce."""

    outcome: StepOutcome
    usage: Usage


@dataclass(frozen=True)
class Chunk:
    """A piece of streamed text; the last chunk has no text and carries the final usage."""

    text: str = ""
    usage: Usage | None = None


class Adapter(Protocol):
    """A provider behind the gateway. Failures are `LlmProviderError` with a fixed reason."""

    # Whether `complete_step` is real. An adapter without tool use is refused a tool step.
    tool_use: bool

    async def complete(self, request: LlmRequest) -> Completion: ...

    async def complete_step(self, request: LlmRequest) -> StepCompletion: ...

    def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]: ...
