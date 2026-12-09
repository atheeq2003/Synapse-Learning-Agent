"""Claude through the Anthropic SDK: the only file that imports it."""

from collections.abc import AsyncGenerator

import anthropic
from anthropic.types import MessageParam
from pydantic import SecretStr

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Usage
from synapse.platform.llm.errors import LlmProviderError

REQUEST_TIMEOUT_SECONDS = 120.0
MAX_RETRIES = 2


class AnthropicAdapter:
    def __init__(self, api_key: SecretStr, client: anthropic.AsyncAnthropic | None = None) -> None:
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key.get_secret_value(),
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=MAX_RETRIES,
        )

    async def complete(self, request: LlmRequest) -> Completion:
        try:
            response = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_tokens,
                messages=_messages(request),
                system=request.system or anthropic.omit,
            )
        except anthropic.APIError as error:
            raise _translate(error) from None
        text = "".join(block.text for block in response.content if block.type == "text")
        usage = Usage(response.usage.input_tokens, response.usage.output_tokens)
        _check_stop(response.stop_reason, usage)
        return Completion(text=text, usage=usage)

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        try:
            async with self._client.messages.stream(
                model=request.model,
                max_tokens=request.max_tokens,
                messages=_messages(request),
                system=request.system or anthropic.omit,
            ) as stream:
                async for text in stream.text_stream:
                    yield Chunk(text=text)
                final = await stream.get_final_message()
        except anthropic.APIError as error:
            raise _translate(error) from None
        usage = Usage(final.usage.input_tokens, final.usage.output_tokens)
        _check_stop(final.stop_reason, usage)
        yield Chunk(usage=usage)


def _check_stop(stop_reason: str | None, usage: Usage) -> None:
    """A cut-off or refused answer is an error, not a result; the tokens were still billed."""
    if stop_reason == "max_tokens":
        raise LlmProviderError("truncated", usage)
    if stop_reason == "refusal":
        raise LlmProviderError("refused", usage)


def _messages(request: LlmRequest) -> list[MessageParam]:
    return [
        {"role": "user", "content": m.content}
        if m.role == "user"
        else {"role": "assistant", "content": m.content}
        for m in request.messages
    ]


def _translate(error: anthropic.APIError) -> LlmProviderError:
    """A fixed reason for the failure; the provider's own message can quote the prompt."""
    if isinstance(error, anthropic.APITimeoutError):
        return LlmProviderError("timeout")
    if isinstance(error, anthropic.APIConnectionError):
        return LlmProviderError("unreachable")
    if isinstance(error, anthropic.APIStatusError):
        status = error.status_code
        if status in (401, 403):
            return LlmProviderError("auth")
        # Out of credit: the provider answers 402, or a 400 whose text says so. The text is read
        # here only to classify it; it is never kept or passed on.
        if status == 402 or (status == 400 and "credit" in str(error).lower()):
            return LlmProviderError("out_of_credit")
        if status == 429:
            return LlmProviderError("rate_limited")
        if status >= 500:
            return LlmProviderError("unavailable")
        return LlmProviderError("bad_request")
    return LlmProviderError("unknown")
