"""Recorded responses for tests, CI and the compose smoke test. Never calls a network.

A reply is looked up by prompt id, in this order:
1. the mapping given to the adapter;
2. `<prompt id>.txt`: the whole reply;
3. `<prompt id>.json`: replies keyed by the quoted value that follows a marker in the prompt.
   The file holds `marker`, `replies` (value to reply) and an optional `default`. The value is
   the first line after the marker that is not blank and not a `<data ...>` tag, so a prompt that
   names one concept per call can get that concept's reply.
"""

import json
from collections.abc import AsyncGenerator, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Usage
from synapse.platform.llm.errors import LlmProviderError

CHUNK_SIZE = 16
CHARS_PER_TOKEN = 4


class KeyedReplies(BaseModel):
    """A `<prompt id>.json` reply file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    marker: str = Field(min_length=1)
    replies: dict[str, Any]
    default: Any | None = None

    def reply_for(self, text: str) -> str:
        key = _quoted_after(self.marker, text)
        if key is not None and key in self.replies:
            value = self.replies[key]
        elif self.default is not None:
            value = self.default
        else:
            raise LlmProviderError("fixture_missing")
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class FixtureAdapter:
    """Answers each prompt id with a stored text, from a mapping and/or files in a directory."""

    def __init__(
        self, responses: Mapping[str, str] | None = None, directory: Path | None = None
    ) -> None:
        self._responses = dict(responses or {})
        self._directory = directory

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

    async def complete(self, request: LlmRequest) -> Completion:
        text = self._reply(request)
        return Completion(text=text, usage=self._usage(request, text))

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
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


def _tokens(characters: int) -> int:
    return -(-characters // CHARS_PER_TOKEN)
