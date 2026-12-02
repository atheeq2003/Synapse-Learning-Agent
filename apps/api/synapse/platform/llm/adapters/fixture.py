"""Recorded responses for tests, CI and the compose smoke test. Never calls a network."""

from collections.abc import AsyncGenerator, Mapping
from pathlib import Path

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Usage
from synapse.platform.llm.errors import LlmProviderError

CHUNK_SIZE = 16
CHARS_PER_TOKEN = 4


class FixtureAdapter:
    """Answers each prompt id with a stored text, from a mapping and/or `<prompt id>.txt` files."""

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

    def _usage(self, request: LlmRequest, text: str) -> Usage:
        sent = len(request.system or "") + sum(len(m.content) for m in request.messages)
        return Usage(_tokens(sent), _tokens(len(text)))

    async def complete(self, request: LlmRequest) -> Completion:
        text = self._text_for(request.prompt_id)
        return Completion(text=text, usage=self._usage(request, text))

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        text = self._text_for(request.prompt_id)
        for start in range(0, len(text), CHUNK_SIZE):
            yield Chunk(text=text[start : start + CHUNK_SIZE])
        yield Chunk(usage=self._usage(request, text))


def _tokens(characters: int) -> int:
    return -(-characters // CHARS_PER_TOKEN)
