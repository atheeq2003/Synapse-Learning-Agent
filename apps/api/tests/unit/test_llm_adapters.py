from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from synapse.platform.llm.adapters.anthropic import AnthropicAdapter
from synapse.platform.llm.adapters.base import LlmRequest, Message, Usage
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.steps import FinalAnswer, ToolCall, ToolSpec

pytestmark = pytest.mark.anyio

REQUEST = LlmRequest(
    model="m",
    system="be brief",
    messages=(Message("user", "hi"), Message("assistant", "yo"), Message("user", "again")),
    max_tokens=50,
    prompt_id="p@v1",
)
HTTP_REQUEST = httpx2.Request("POST", "https://api.invalid/v1/messages")
LEAK = "the-prompt-text-the-provider-quoted"


def status_error(
    cls: type[anthropic.APIStatusError], status: int, message: str = LEAK
) -> anthropic.APIStatusError:
    return cls(message, response=httpx2.Response(status, request=HTTP_REQUEST), body=None)


class Stream:
    def __init__(
        self,
        parts: list[str],
        usage: Usage,
        fail: Exception | None = None,
        stop_reason: str = "end_turn",
    ) -> None:
        self.parts, self.usage, self.fail, self.stop_reason = parts, usage, fail, stop_reason

    async def __aenter__(self) -> "Stream":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    @property
    def text_stream(self) -> AsyncIterator[str]:
        async def run() -> AsyncIterator[str]:
            for part in self.parts:
                yield part
            if self.fail:
                raise self.fail

        return run()

    async def get_final_message(self) -> Any:
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            usage=SimpleNamespace(
                input_tokens=self.usage.input_tokens, output_tokens=self.usage.output_tokens
            ),
        )


class StubMessages:
    def __init__(self, answer: Any = None, error: Exception | None = None) -> None:
        self.answer, self.error = answer, error
        self.calls: list[dict[str, Any]] = []
        self.streams: list[Stream] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.answer

    def stream(self, **kwargs: Any) -> Stream:
        self.calls.append(kwargs)
        return self.streams[0]


def adapter(messages: StubMessages) -> AnthropicAdapter:
    client = cast(anthropic.AsyncAnthropic, SimpleNamespace(messages=messages))
    return AnthropicAdapter(SecretStr("sk-test"), client=client)


async def test_complete_joins_text_blocks_and_reads_usage() -> None:
    answer = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="Hello "),
            SimpleNamespace(type="tool_use", text="ignored"),
            SimpleNamespace(type="text", text="world"),
        ],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
    )
    messages = StubMessages(answer)
    completion = await adapter(messages).complete(REQUEST)
    assert completion.text == "Hello world"
    assert completion.usage == Usage(11, 7)
    sent = messages.calls[0]
    assert sent["model"] == "m"
    assert sent["max_tokens"] == 50
    assert sent["system"] == "be brief"
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]


async def test_no_system_text_is_left_out() -> None:
    answer = SimpleNamespace(
        content=[], stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=0)
    )
    messages = StubMessages(answer)
    request = LlmRequest("m", None, (Message("user", "hi"),), 10, "p@v1")
    await adapter(messages).complete(request)
    assert messages.calls[0]["system"] is anthropic.omit


async def test_stream_gives_text_then_usage() -> None:
    messages = StubMessages()
    messages.streams.append(Stream(["a", "b"], Usage(5, 2)))
    chunks = [chunk async for chunk in adapter(messages).stream(REQUEST)]
    assert [c.text for c in chunks] == ["a", "b", ""]
    assert chunks[-1].usage == Usage(5, 2)
    assert all(c.usage is None for c in chunks[:-1])


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (anthropic.APITimeoutError(request=HTTP_REQUEST), "timeout"),
        (anthropic.APIConnectionError(message=LEAK, request=HTTP_REQUEST), "unreachable"),
        (status_error(anthropic.AuthenticationError, 401), "auth"),
        (status_error(anthropic.RateLimitError, 429), "rate_limited"),
        (status_error(anthropic.InternalServerError, 529), "unavailable"),
        (status_error(anthropic.BadRequestError, 400), "bad_request"),
        (status_error(anthropic.BadRequestError, 400, "bad field"), "bad_request"),
        (status_error(anthropic.APIStatusError, 402), "out_of_credit"),
        (
            status_error(anthropic.BadRequestError, 400, "Your credit balance is too low"),
            "out_of_credit",
        ),
        (anthropic.APIError(LEAK, request=HTTP_REQUEST, body=None), "unknown"),
    ],
)
async def test_provider_failures_become_a_fixed_reason(
    error: anthropic.APIError, reason: str
) -> None:
    with pytest.raises(LlmProviderError) as caught:
        await adapter(StubMessages(error=error)).complete(REQUEST)
    assert str(caught.value) == f"llm_provider: {reason}"
    assert LEAK not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("stop_reason", "reason"), [("max_tokens", "truncated"), ("refusal", "refused")]
)
async def test_a_cut_off_or_refused_answer_is_an_error_that_keeps_its_usage(
    stop_reason: str, reason: str
) -> None:
    answer = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="partial")],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=9, output_tokens=4),
    )
    with pytest.raises(LlmProviderError) as caught:
        await adapter(StubMessages(answer)).complete(REQUEST)
    assert str(caught.value) == f"llm_provider: {reason}"
    assert caught.value.usage == Usage(9, 4)


async def test_a_cut_off_stream_is_an_error_after_its_text() -> None:
    messages = StubMessages()
    messages.streams.append(Stream(["a"], Usage(3, 2), stop_reason="max_tokens"))
    stream = adapter(messages).stream(REQUEST)
    assert (await anext(stream)).text == "a"
    with pytest.raises(LlmProviderError, match="truncated") as caught:
        await anext(stream)
    assert caught.value.usage == Usage(3, 2)


async def test_stream_failure_becomes_a_fixed_reason() -> None:
    messages = StubMessages()
    failure = status_error(anthropic.RateLimitError, 429)
    messages.streams.append(Stream(["a"], Usage(1, 1), fail=failure))
    stream = adapter(messages).stream(REQUEST)
    assert (await anext(stream)).text == "a"
    with pytest.raises(LlmProviderError, match="rate_limited"):
        await anext(stream)


LOOKUP = ToolSpec(
    "lookup_concept",
    "Find a concept by its name.",
    {"type": "object", "properties": {"name": {"type": "string"}}},
)
STEP_REQUEST = LlmRequest(
    model="m",
    system=None,
    messages=(Message("user", "hi"),),
    max_tokens=50,
    prompt_id="p@v1",
    tools=(LOOKUP,),
)


def turn(content: list[Any], stop_reason: str, input_tokens: int = 12, output: int = 4) -> Any:
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output),
    )


def tool_block(name: str, arguments: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id="toolu_1", name=name, input=arguments)


async def test_a_step_offers_the_tools_with_parallel_calls_off() -> None:
    messages = StubMessages(turn([tool_block("lookup_concept", {"name": "rnn"})], "tool_use"))
    completion = await adapter(messages).complete_step(STEP_REQUEST)
    assert completion.outcome == ToolCall("lookup_concept", {"name": "rnn"})
    assert completion.usage == Usage(12, 4)
    sent = messages.calls[0]
    assert sent["tools"] == [
        {
            "name": "lookup_concept",
            "description": "Find a concept by its name.",
            "input_schema": LOOKUP.input_schema,
        }
    ]
    assert sent["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}


async def test_a_text_only_step_is_a_final_answer() -> None:
    answer = turn(
        [SimpleNamespace(type="text", text="Start "), SimpleNamespace(type="text", text="here.")],
        "end_turn",
    )
    completion = await adapter(StubMessages(answer)).complete_step(STEP_REQUEST)
    assert completion.outcome == FinalAnswer("Start here.")


async def test_two_tool_calls_in_one_turn_are_refused_and_still_billed() -> None:
    answer = turn([tool_block("lookup_concept", {}), tool_block("lookup_concept", {})], "tool_use")
    with pytest.raises(LlmProviderError) as raised:
        await adapter(StubMessages(answer)).complete_step(STEP_REQUEST)
    assert raised.value.detail == "several_tool_calls"
    assert raised.value.usage == Usage(12, 4)


async def test_a_tool_stop_without_a_call_is_an_error() -> None:
    with pytest.raises(LlmProviderError, match="no_tool_call"):
        await adapter(StubMessages(turn([], "tool_use"))).complete_step(STEP_REQUEST)


async def test_a_step_cut_off_at_the_token_limit_is_an_error() -> None:
    with pytest.raises(LlmProviderError, match="truncated"):
        await adapter(StubMessages(turn([], "max_tokens"))).complete_step(STEP_REQUEST)


async def test_tool_arguments_that_are_not_an_object_are_an_error() -> None:
    answer = turn([tool_block("lookup_concept", "not an object")], "tool_use")
    with pytest.raises(LlmProviderError, match="bad_tool_arguments"):
        await adapter(StubMessages(answer)).complete_step(STEP_REQUEST)


async def test_a_failed_step_is_translated_without_the_provider_text() -> None:
    failure = status_error(anthropic.RateLimitError, 429)
    with pytest.raises(LlmProviderError) as raised:
        await adapter(StubMessages(error=failure)).complete_step(STEP_REQUEST)
    assert raised.value.detail == "rate_limited"
    assert LEAK not in str(raised.value)
