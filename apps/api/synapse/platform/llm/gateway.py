"""The one door to a language model: `generate`, `stream` and `structured`.

Feature code names a prompt (`<name>@v<N>`) and, if it wants, a role; config decides the provider
and model. Every call, whether it succeeds or fails, ends with one Langfuse generation, one span
and one log line holding ids and numbers only, never prompt or answer text.

Order inside a call: load the prompt, choose role and model, start the span and the generation,
call the adapter, compute cost from the price table, then record. Checks that must happen before
the provider call (budget, circuit breaker, key choice) belong at the start of `_begin`.
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Final

import structlog
from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from synapse.platform.llm.adapters.anthropic import AnthropicAdapter
from synapse.platform.llm.adapters.base import Adapter, LlmRequest, Message, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.config import LlmConfig, Provider, Role, load_llm_config
from synapse.platform.llm.cost import cost_micro_usd
from synapse.platform.llm.errors import LlmConfigError, LlmError, LlmOutputInvalid, LlmPromptError
from synapse.platform.llm.langfuse import CallInfo, CallResult, Recorder, build_recorder
from synapse.platform.llm.prompts import Prompt, PromptStore
from synapse.platform.settings import Settings

log = structlog.get_logger("synapse.platform.llm")
tracer = trace.get_tracer("synapse.platform.llm")

FENCE: Final = re.compile(r"^```(?:json)?\s*\n(?P<body>.*?)\n```\s*$", re.DOTALL)


@dataclass(frozen=True)
class LlmResult:
    """What a finished call knows. Stored artifacts keep `prompt_id` and `model`."""

    text: str
    prompt_id: str
    model: str
    usage: Usage
    cost_micro_usd: int


@dataclass(frozen=True)
class Structured[T: BaseModel]:
    value: T
    result: LlmResult


@dataclass(frozen=True)
class StreamPiece:
    """A text piece, or (last) the finished result with the full text and cost."""

    text: str = ""
    done: LlmResult | None = None


class _Call:
    """One call in flight. Finishes exactly once: the first `succeed` or `fail` wins."""

    def __init__(
        self,
        gateway: "LlmGateway",
        prompt: Prompt,
        role: Role,
        provider: Provider,
        model: str,
        request: LlmRequest,
        user_ref: str | None,
    ) -> None:
        self.gateway = gateway
        self.prompt = prompt
        self.role = role
        self.provider = provider
        self.model = model
        self.request = request
        self.started = time.perf_counter()
        self.done = False
        self.span = tracer.start_span("llm.call")
        context = self.span.get_span_context()
        trace_id = f"{context.trace_id:032x}" if context.is_valid else None
        self.generation = gateway.recorder.start(
            CallInfo(
                prompt_id=prompt.id,
                prompt_version=prompt.meta.version,
                role=role,
                provider=provider,
                model=model,
                max_tokens=request.max_tokens,
                user_ref=user_ref,
                trace_id=trace_id,
            )
        )

    def _cost(self, usage: Usage | None) -> int | None:
        if usage is None:
            return None
        price = self.gateway.config.price(self.model)
        return cost_micro_usd(price, usage.input_tokens, usage.output_tokens)

    def succeed(self, text: str, usage: Usage) -> LlmResult:
        cost = self._cost(usage)
        assert cost is not None  # noqa: S101 - usage is set, so cost is too
        self._finish("ok", None, usage, cost, text)
        return LlmResult(text, self.prompt.id, self.model, usage, cost)

    def fail(self, error: BaseException, usage: Usage | None = None) -> None:
        if isinstance(error, LlmError):
            code = str(error)
        elif isinstance(error, asyncio.CancelledError | GeneratorExit):
            code = "cancelled"
        else:
            code = f"unexpected: {type(error).__name__}"
        self._finish("error", code, usage, self._cost(usage), None)

    def _finish(
        self,
        outcome: str,
        code: str | None,
        usage: Usage | None,
        cost: int | None,
        output: str | None,
    ) -> None:
        if self.done:
            return
        self.done = True
        latency_ms = round((time.perf_counter() - self.started) * 1000)
        with_text = self.gateway.trace_text
        self.generation.finish(
            CallResult(
                outcome="ok" if outcome == "ok" else "error",
                error_code=code,
                usage=usage,
                cost_micro_usd=cost,
                latency_ms=latency_ms,
                input_text=_input_text(self.request) if with_text else None,
                output_text=output if with_text else None,
            )
        )
        self.span.set_attribute("llm.prompt_id", self.prompt.id)
        self.span.set_attribute("llm.role", self.role)
        self.span.set_attribute("llm.model", self.model)
        self.span.set_attribute("llm.outcome", outcome)
        if usage is not None:
            self.span.set_attribute("llm.input_tokens", usage.input_tokens)
            self.span.set_attribute("llm.output_tokens", usage.output_tokens)
        if cost is not None:
            self.span.set_attribute("llm.cost_micro_usd", cost)
        self.span.end()
        log.info(
            "llm_call",
            prompt_id=self.prompt.id,
            role=self.role,
            provider=self.provider,
            model=self.model,
            outcome=outcome,
            error_code=code,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            cost_micro_usd=cost,
            latency_ms=latency_ms,
        )


class LlmGateway:
    def __init__(
        self,
        *,
        config: LlmConfig,
        prompts: PromptStore,
        adapters: Mapping[Provider, Adapter],
        recorder: Recorder,
        trace_text: bool,
    ) -> None:
        self.config = config
        self.prompts = prompts
        self.adapters = adapters
        self.recorder = recorder
        self.trace_text = trace_text

    async def generate(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
    ) -> LlmResult:
        call, adapter = self._begin(prompt_id, variables, messages, role, user_ref)
        try:
            completion = await adapter.complete(call.request)
        except BaseException as error:
            call.fail(error)
            raise
        return call.succeed(completion.text, completion.usage)

    async def stream(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
    ) -> AsyncGenerator[StreamPiece]:
        call, adapter = self._begin(prompt_id, variables, messages, role, user_ref)
        parts: list[str] = []
        usage: Usage | None = None
        try:
            # Closed with this generator, so an early exit also closes the provider's stream.
            async with aclosing(adapter.stream(call.request)) as chunks:
                async for chunk in chunks:
                    if chunk.text:
                        parts.append(chunk.text)
                        yield StreamPiece(text=chunk.text)
                    if chunk.usage is not None:
                        usage = chunk.usage
            if usage is None:
                raise LlmOutputInvalid("stream ended without usage")
        except BaseException as error:
            call.fail(error, usage)
            raise
        yield StreamPiece(done=call.succeed("".join(parts), usage))

    async def structured[T: BaseModel](
        self,
        model: type[T],
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
    ) -> Structured[T]:
        """Call, then parse the answer into `model`. Invalid output is an error, never repaired."""
        call, adapter = self._begin(prompt_id, variables, messages, role, user_ref)
        usage: Usage | None = None
        try:
            if call.prompt.output_model() is not model:
                raise LlmPromptError(f"{prompt_id}: output schema is not {model.__name__}")
            completion = await adapter.complete(call.request)
            usage = completion.usage
            value = _parse(model, completion.text)
        except BaseException as error:
            call.fail(error, usage)
            raise
        return Structured(value, call.succeed(completion.text, usage))

    def _begin(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None,
        messages: Sequence[Message] | None,
        role: Role | None,
        user_ref: str | None,
    ) -> tuple[_Call, Adapter]:
        prompt = self.prompts.get(prompt_id)
        chosen = role or prompt.meta.role
        spec = self.config.spec(chosen)
        adapter = self.adapters.get(spec.provider)
        if adapter is None:
            raise LlmConfigError(f"provider {spec.provider} is not set up")
        text = prompt.render(dict(variables or {}))
        request = LlmRequest(
            model=spec.model,
            system=text if messages else None,
            messages=tuple(messages) if messages else (Message("user", text),),
            max_tokens=prompt.meta.max_tokens,
            prompt_id=prompt.id,
        )
        return _Call(self, prompt, chosen, spec.provider, spec.model, request, user_ref), adapter


def _parse[T: BaseModel](model: type[T], text: str) -> T:
    fenced = FENCE.match(text.strip())
    raw = fenced["body"] if fenced else text
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        # Field paths only: `input_value` would put model text in Sentry.
        places = sorted({".".join(str(p) for p in e["loc"]) or "(root)" for e in error.errors()})
        raise LlmOutputInvalid(f"{model.__name__} at {', '.join(places)}") from None


def _input_text(request: LlmRequest) -> str:
    return json.dumps({"system": request.system, "messages": [m.content for m in request.messages]})


def build_gateway(settings: Settings, prompts: PromptStore | None = None) -> LlmGateway:
    """The gateway for this process: real adapters for the keys that are set, plus `fixture`."""
    adapters: dict[Provider, Adapter] = {"fixture": FixtureAdapter()}
    if settings.anthropic_api_key is not None:
        adapters["anthropic"] = AnthropicAdapter(settings.anthropic_api_key)
    return LlmGateway(
        config=load_llm_config(),
        prompts=prompts or PromptStore(),
        adapters=adapters,
        recorder=build_recorder(settings),
        trace_text=settings.llm_text_traced(),
    )
