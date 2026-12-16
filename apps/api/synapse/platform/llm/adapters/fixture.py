"""Recorded responses for tests, CI and the compose smoke test. Never calls a network.

A reply is looked up by prompt id, in this order:
1. the mapping given to the adapter;
2. `<prompt id>.txt`: the whole reply;
3. `<prompt id>.json`: replies keyed by the quoted value that follows a marker in the prompt.
   The file holds `marker`, `replies` (value to reply), an optional `echo` and an optional
   `default`. The value is the first line after the marker that is not blank and not a `<data ...>`
   tag, so a prompt that names one concept per call can get that concept's reply. A value with no
   listed reply gets the `echo` reply, with every "$value" in it replaced by the value (so a load
   test can name topics it has never seen), and then the `default`.
"""

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, StepCompletion, Usage
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.steps import FinalAnswer, StepOutcome, ToolCall, outcome_text

CHUNK_SIZE = 16
CHARS_PER_TOKEN = 4


class RecordedStep(BaseModel):
    """One step of a recorded tool sequence: a tool call (`tool` and `arguments`) or an answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    answer: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "RecordedStep":
        if (self.tool is None) == (self.answer is None):
            raise ValueError("a recorded step is a tool call or an answer, not both")
        return self

    def outcome(self) -> StepOutcome:
        if self.tool is not None:
            return ToolCall(self.tool, dict(self.arguments))
        return FinalAnswer(self.answer or "")


class RecordedSteps(BaseModel):
    """A `<prompt id>.steps.json` recording: the steps a tool sequence replays, in order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    steps: list[RecordedStep] = Field(min_length=1)


class KeyedReplies(BaseModel):
    """A `<prompt id>.json` reply file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    marker: str = Field(min_length=1)
    replies: dict[str, Any]
    echo: Any | None = None
    default: Any | None = None

    def reply_for(self, text: str) -> str:
        key = _quoted_after(self.marker, text)
        if key is not None and key in self.replies:
            value = self.replies[key]
        elif key is not None and self.echo is not None:
            value = _fill(self.echo, key)
        elif self.default is not None:
            value = self.default
        else:
            raise LlmProviderError("fixture_missing")
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class FixtureAdapter:
    """Answers each prompt id with a stored text, from a mapping and/or files in a directory.

    A tool step replays a recorded sequence: each step call on a prompt id takes the next step of
    that prompt's sequence (`steps` mapping, else `<prompt id>.steps.json`). The position is kept
    by this adapter instance, so a new instance replays from the first step. A sequence that runs
    out is a `fixture_missing` failure.
    """

    tool_use = True

    def __init__(
        self,
        responses: Mapping[str, str] | None = None,
        directory: Path | None = None,
        steps: Mapping[str, Sequence[StepOutcome]] | None = None,
        latency_seconds: float = 0.0,
    ) -> None:
        self._responses = dict(responses or {})
        self._directory = directory
        # Each reply waits this long before it starts, to stand in for a model's first-token time.
        self._latency = latency_seconds
        self._steps: dict[str, tuple[StepOutcome, ...]] = {
            prompt_id: tuple(sequence) for prompt_id, sequence in (steps or {}).items()
        }
        self._positions: dict[str, int] = {}

    def _text_for(self, prompt_id: str) -> str:
        if prompt_id in self._responses:
            return self._responses[prompt_id]
        if self._directory is not None:
            path = self._directory / f"{prompt_id}.txt"
            if path.is_file():
                return path.read_text(encoding="utf-8")
        raise LlmProviderError("fixture_missing")

    def _keyed_for(self, prompt_id: str) -> KeyedReplies | None:
        if self._directory is None or prompt_id in self._responses:
            return None
        path = self._directory / f"{prompt_id}.json"
        if not path.is_file():
            return None
        return KeyedReplies.model_validate_json(path.read_text(encoding="utf-8"))

    def _reply(self, request: LlmRequest) -> str:
        keyed = self._keyed_for(request.prompt_id)
        if keyed is None:
            return self._text_for(request.prompt_id)
        sent = "\n".join([request.system or "", *(m.content for m in request.messages)])
        return keyed.reply_for(sent)

    def _usage(self, request: LlmRequest, text: str) -> Usage:
        sent = len(request.system or "") + sum(len(m.content) for m in request.messages)
        return Usage(_tokens(sent), _tokens(len(text)))

    def _recorded_steps(self, prompt_id: str) -> tuple[StepOutcome, ...] | None:
        if self._directory is None:
            return None
        path = self._directory / f"{prompt_id}.steps.json"
        if not path.is_file():
            return None
        recorded = RecordedSteps.model_validate_json(path.read_text(encoding="utf-8"))
        return tuple(step.outcome() for step in recorded.steps)

    def _next_step(self, prompt_id: str) -> StepOutcome:
        queue = self._steps.get(prompt_id)
        if queue is None:
            queue = self._recorded_steps(prompt_id)
            if queue is None:
                raise LlmProviderError("fixture_missing")
            self._steps[prompt_id] = queue
        position = self._positions.get(prompt_id, 0)
        if position >= len(queue):
            raise LlmProviderError("fixture_missing")
        self._positions[prompt_id] = position + 1
        return queue[position]

    async def _wait(self) -> None:
        if self._latency > 0:
            await asyncio.sleep(self._latency)

    async def complete(self, request: LlmRequest) -> Completion:
        await self._wait()
        text = self._reply(request)
        return Completion(text=text, usage=self._usage(request, text))

    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        await self._wait()
        outcome = self._next_step(request.prompt_id)
        produced = outcome_text(outcome)
        return StepCompletion(outcome=outcome, usage=self._usage(request, produced))

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        await self._wait()
        text = self._reply(request)
        for start in range(0, len(text), CHUNK_SIZE):
            yield Chunk(text=text[start : start + CHUNK_SIZE])
        yield Chunk(usage=self._usage(request, text))


def _quoted_after(marker: str, text: str) -> str | None:
    index = text.find(marker)
    if index < 0:
        return None
    for line in text[index + len(marker) :].splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("<"):
            return stripped
    return None


def _fill(template: Any, value: str) -> Any:
    """The template with every "$value" in its strings replaced by the value."""
    if isinstance(template, str):
        return template.replace("$value", value)
    if isinstance(template, list):
        return [_fill(item, value) for item in template]
    if isinstance(template, dict):
        return {key: _fill(item, value) for key, item in template.items()}
    return template


def _tokens(characters: int) -> int:
    return -(-characters // CHARS_PER_TOKEN)
