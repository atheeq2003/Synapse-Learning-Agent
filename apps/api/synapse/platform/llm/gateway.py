"""The one door to a language model: `generate`, `stream` and `structured`.

Feature code names a prompt (`<name>@v<N>`) and, if it wants, a role; config decides the provider
and model. Every call that reaches the provider, whether it succeeds or fails, ends with one
Langfuse generation, one span and one log line holding ids and numbers only, never prompt or
answer text. A call refused before it starts (unknown prompt, bad variables, provider not set up)
records nothing.

Order inside a call: load the prompt, choose role and model, reserve budget (when the instance
runs budgets; a call names `user_id`, or `shared=True` for shared content), start the
span and the generation, call the adapter, compute cost from the price table, record,
then settle that same cost (or release the hold when the call cost nothing).
Reserve, call and settle are separate short transactions; none is open during the provider call.
A call refused for budget starts nothing and records nothing. Other checks that must happen
before the provider call (circuit breaker, key choice) belong in `_begin` too.
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace
from opentelemetry.trace import StatusCode
from pydantic import BaseModel, SecretStr, ValidationError

from synapse.platform.llm.adapters.anthropic import AnthropicAdapter
from synapse.platform.llm.adapters.base import Adapter, Chunk, LlmRequest, Usage
from synapse.platform.llm.adapters.base import Message as Message  # re-exported for agents
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.budget import INSTANCE_ACCOUNT, BudgetPort, CallEstimate, Reservation
from synapse.platform.llm.config import (
    FIXTURE_REPLIES_DIR,
    LlmConfig,
    Provider,
    ReducedProfile,
    Role,
    RoleSpec,
    load_llm_config,
    with_fixture_roles,
)
from synapse.platform.llm.cost import cost_micro_usd
from synapse.platform.llm.errors import (
    LlmConfigError,
    LlmError,
    LlmKeyError,
    LlmOutputInvalid,
    LlmPromptError,
    LlmProviderError,
    LlmToolsUnsupportedError,
)
from synapse.platform.llm.keys import KeyPort, LearnerKey
from synapse.platform.llm.langfuse import CallInfo, CallResult, Recorder, build_recorder
from synapse.platform.llm.prompts import Prompt, PromptStore
from synapse.platform.llm.reduced import shorten_history
from synapse.platform.llm.steps import StepOutcome, ToolSpec, outcome_text
from synapse.platform.settings import Settings

log = structlog.get_logger("synapse.platform.llm")
tracer = trace.get_tracer("synapse.platform.llm")

FENCE: Final = re.compile(r"^```(?:json)?\s*\n(?P<body>.*?)\n```\s*$", re.DOTALL)
# Providers a learner may bring a key for. Only calls on these providers look a key up.
LEARNER_PROVIDERS: Final = frozenset({"anthropic"})


@dataclass(frozen=True)
class LlmResult:
    """What a finished call knows. Stored artifacts keep `prompt_id` and `model`."""

    text: str
    prompt_id: str
    model: str
    usage: Usage
    cost_micro_usd: int
    # True when the call used the learner's own key: no budget rows, and the result is theirs.
    learner_key: bool = False


@dataclass(frozen=True)
class Structured[T: BaseModel]:
    value: T
    result: LlmResult


@dataclass(frozen=True)
class StreamPiece:
    """A text piece, or (last) the finished result with the full text and cost."""

    text: str = ""
    done: LlmResult | None = None


@dataclass(frozen=True)
class StepResult:
    """One tool step: a tool call to run (its arguments are not checked yet) or a final answer."""

    outcome: StepOutcome
    result: LlmResult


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
        reservation: Reservation | None = None,
        learner: bool = False,
        reduced: bool = False,
    ) -> None:
        self.gateway = gateway
        self.reservation = reservation
        self.learner = learner
        self.reduced = reduced
        self.final_cost: int | None = None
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
        return LlmResult(text, self.prompt.id, self.model, usage, cost, self.learner)

    async def close_budget(self) -> None:
        """Settle the cost the generation recorded, or release the hold when there is none. A
        failure here is logged and swallowed: the sweeper releases the hold when it expires."""
        port = self.gateway.budget
        reservation = self.reservation
        if port is None or reservation is None:
            return
        self.reservation = None
        try:
            if self.final_cost is None:
                await port.release(reservation)
            else:
                await port.settle(reservation, self.final_cost)
        except Exception as error:
            log.error(
                "budget_close_failed",
                prompt_id=self.prompt.id,
                reservation_id=str(reservation.id),
                error_type=type(error).__name__,
            )

    def fail(self, error: BaseException, usage: Usage | None = None) -> BaseException:
        """Record the failure; return what to raise: `error`, or a text-free stand-in for it."""
        if isinstance(error, TimeoutError):
            error = LlmProviderError("timeout")  # the deadline, or a provider's own timeout
        if usage is None and isinstance(error, LlmProviderError):
            usage = error.usage  # answered and billed, but unusable
        # The learner's key failed: name the key's problem. Never fall back to another key.
        if self.learner and isinstance(error, LlmProviderError) and error.detail in _KEY_REASONS:
            error = LlmKeyError(_KEY_REASONS[error.detail], self.provider)
        if isinstance(error, LlmError):
            code = str(error)
        elif isinstance(error, asyncio.CancelledError | GeneratorExit):
            code = "cancelled"
        else:
            code = f"unexpected: {type(error).__name__}"
        self._finish("error", code, usage, self._cost(usage), None)
        if isinstance(error, Exception) and not isinstance(error, LlmError):
            # Its message may quote the prompt or the answer, and exceptions reach Sentry.
            return LlmProviderError("unexpected")
        return error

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
        self.final_cost = cost  # the number Langfuse gets is the number the budget settles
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
        self.span.set_attribute("llm.reduced", self.reduced)
        if outcome == "error":
            self.span.set_status(StatusCode.ERROR, code)
        if self.request.tools:
            self.span.set_attribute("llm.tool_count", len(self.request.tools))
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
            learner_key=self.learner,
            reduced=self.reduced,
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
        budget: BudgetPort | None = None,
        deadline_seconds: float | None = None,
        keys: KeyPort | None = None,
        learner_adapter: Callable[[SecretStr], Adapter] = AnthropicAdapter,
    ) -> None:
        self.deadline_seconds = deadline_seconds
        self.config = config
        self.prompts = prompts
        self.adapters = adapters
        self.recorder = recorder
        self.trace_text = trace_text
        self.budget = budget
        self.keys = keys
        self.learner_adapter = learner_adapter

    async def flush(self) -> None:
        """Send what the recorder still holds. Call it as the process ends; it never raises."""
        try:
            await asyncio.to_thread(self.recorder.flush)
        except Exception as error:
            log.warning("llm_flush_failed", error_type=type(error).__name__)

    async def generate(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
        user_id: UUID | None = None,
        shared: bool = False,
    ) -> LlmResult:
        call, adapter = await self._begin(
            prompt_id, variables, messages, role, user_ref, user_id, shared
        )
        try:
            async with asyncio.timeout(self.deadline_seconds):
                completion = await adapter.complete(call.request)
        except BaseException as error:
            failure = call.fail(error)
            await call.close_budget()
            raise failure from None
        result = call.succeed(completion.text, completion.usage)
        await call.close_budget()
        return result

    async def stream(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
        user_id: UUID | None = None,
        shared: bool = False,
    ) -> AsyncGenerator[StreamPiece]:
        call, adapter = await self._begin(
            prompt_id, variables, messages, role, user_ref, user_id, shared
        )
        parts: list[str] = []
        usage: Usage | None = None
        try:
            # One deadline for the whole stream. It guards each wait for the provider, never a
            # `yield`, so a slow consumer cannot have a timeout land in its own task.
            deadline_at = (
                None
                if self.deadline_seconds is None
                else asyncio.get_running_loop().time() + self.deadline_seconds
            )
            # Closed with this generator, so an early exit also closes the provider's stream.
            async with aclosing(adapter.stream(call.request)) as chunks:
                try:
                    while True:
                        try:
                            async with asyncio.timeout_at(deadline_at):
                                chunk = await anext(chunks)
                        except StopAsyncIteration:
                            break
                        if chunk.text:
                            parts.append(chunk.text)
                            yield StreamPiece(text=chunk.text)
                        if chunk.usage is not None:
                            usage = chunk.usage
                except GeneratorExit:
                    # The consumer left early, but the provider bills what it generated: read
                    # on for the final usage so the generation records tokens and cost.
                    usage = await _drain_usage(chunks, usage, deadline_at)
                    raise
            if usage is None:
                raise LlmOutputInvalid("stream ended without usage")
        except BaseException as error:
            failure = call.fail(error, usage)
            await call.close_budget()
            raise failure from None
        result = call.succeed("".join(parts), usage)
        await call.close_budget()
        yield StreamPiece(done=result)

    async def step(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        tools: Sequence[ToolSpec],
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
        user_id: UUID | None = None,
        shared: bool = False,
    ) -> StepResult:
        """One turn with a closed tool list: the model returns one tool call or a final answer.

        The same order as every call: refusal checks, key, breaker and budget reserve, the call,
        the price, the record, then the settle. A model or adapter that cannot make tool calls is
        refused before the reserve, with nothing recorded. The caller parses and checks any
        arguments; this method never runs a tool.
        """
        offered = tuple(tools)
        if not offered:
            raise ValueError("a tool step needs at least one tool")
        names = [spec.name for spec in offered]
        if len(set(names)) != len(names):
            raise ValueError("tool names in one step must be unique")
        call, adapter = await self._begin(
            prompt_id, variables, messages, role, user_ref, user_id, shared, tools=offered
        )
        usage: Usage | None = None
        try:
            async with asyncio.timeout(self.deadline_seconds):
                completion = await adapter.complete_step(call.request)
            usage = completion.usage
        except BaseException as error:
            failure = call.fail(error, usage)
            await call.close_budget()
            raise failure from None
        result = call.succeed(outcome_text(completion.outcome), usage)
        await call.close_budget()
        return StepResult(completion.outcome, result)

    async def structured[T: BaseModel](
        self,
        model: type[T],
        prompt_id: str,
        variables: Mapping[str, str] | None = None,
        *,
        messages: Sequence[Message] | None = None,
        role: Role | None = None,
        user_ref: str | None = None,
        user_id: UUID | None = None,
        shared: bool = False,
    ) -> Structured[T]:
        """Call, then parse the answer into `model`. Invalid output is an error, never repaired."""
        call, adapter = await self._begin(
            prompt_id, variables, messages, role, user_ref, user_id, shared
        )
        usage: Usage | None = None
        try:
            if call.prompt.output_model() is not model:
                raise LlmPromptError(f"{prompt_id}: output schema is not {model.__name__}")
            async with asyncio.timeout(self.deadline_seconds):
                completion = await adapter.complete(call.request)
            usage = completion.usage
            value = _parse(model, completion.text)
        except BaseException as error:
            failure = call.fail(error, usage)
            await call.close_budget()
            raise failure from None
        result = call.succeed(completion.text, usage)
        await call.close_budget()
        return Structured(value, result)

    async def _begin(
        self,
        prompt_id: str,
        variables: Mapping[str, str] | None,
        messages: Sequence[Message] | None,
        role: Role | None,
        user_ref: str | None,
        user_id: UUID | None,
        shared: bool,
        tools: tuple[ToolSpec, ...] = (),
    ) -> tuple[_Call, Adapter]:
        if self.budget is not None and (user_id is None) == (not shared):
            # A forgotten user id must not quietly spend the shared instance budget.
            raise ValueError("pass user_id for a user's call, or shared=True for shared content")
        prompt = self.prompts.get(prompt_id)
        chosen = role or prompt.meta.role
        spec: RoleSpec = self.config.spec(chosen)
        # A learner's own key, when they have one for this provider, replaces the instance key for
        # this call only. It is not a fallback: a failing learner key fails the call.
        learner: LearnerKey | None = None
        if self.keys is not None and user_id is not None and spec.provider in LEARNER_PROVIDERS:
            learner = await self.keys.resolve(user_id, spec.provider)
        # Past the soft cap the `large` role runs on the reduced profile. Never for a learner's own
        # key, which is not budgeted.
        profile = await self._reduced_profile(chosen, user_id, learner is not None)
        if profile is not None:
            spec = profile
        if learner is not None:
            adapter: Adapter = self.learner_adapter(learner.api_key)
        else:
            found = self.adapters.get(spec.provider)
            if found is None:
                raise LlmConfigError(f"provider {spec.provider} is not set up")
            adapter = found
        if tools and not (spec.tool_use and adapter.tool_use):
            raise LlmToolsUnsupportedError(
                f"the {chosen} role's model {spec.model} cannot make tool calls"
            )
        max_tokens = prompt.meta.max_tokens
        expected_output = prompt.meta.expected_output_tokens or prompt.meta.max_tokens
        history: tuple[Message, ...] = tuple(messages or ())
        if profile is not None:
            max_tokens = min(max_tokens, profile.max_output_tokens)
            expected_output = min(expected_output, profile.max_output_tokens)
            history = shorten_history(history, profile.max_history_messages)
        text = prompt.render(dict(variables or {}))
        request = LlmRequest(
            model=spec.model,
            system=text if history else None,
            messages=history or (Message("user", text),),
            max_tokens=max_tokens,
            prompt_id=prompt.id,
            tools=tools,
        )
        reservation = None
        # A learner's call is not budgeted and is not stopped by the instance breaker: no rows.
        if self.budget is not None and learner is None:
            price = self.config.price(spec.model)
            reservation = await self.budget.reserve(
                INSTANCE_ACCOUNT if user_id is None else user_id,
                CallEstimate(
                    input_chars=len(request.system or "")
                    + sum(len(m.content) for m in request.messages),
                    expected_output_tokens=expected_output,
                    input_per_mtok=price.input_per_mtok,
                    output_per_mtok=price.output_per_mtok,
                ),
            )
        call = _Call(
            self,
            prompt,
            chosen,
            spec.provider,
            spec.model,
            request,
            user_ref,
            reservation,
            learner=learner is not None,
            reduced=profile is not None,
        )
        return call, adapter

    async def _reduced_profile(
        self, chosen: Role, user_id: UUID | None, learner: bool
    ) -> ReducedProfile | None:
        """The reduced profile when this call is a `large` call by a budgeted user past their soft
        cap; None otherwise."""
        profile = self.config.reduced
        budget = self.budget
        if profile is None or budget is None or user_id is None or learner or chosen != "large":
            return None
        return profile if await budget.reduced(user_id) else None


# Provider reasons that mean the learner's key is the problem, and the key error each one becomes.
_KEY_REASONS: Final[Mapping[str, str]] = {"auth": "invalid", "out_of_credit": "out_of_credit"}


def _parse[T: BaseModel](model: type[T], text: str) -> T:
    fenced = FENCE.match(text.strip())
    raw = fenced["body"] if fenced else text
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        # Field paths only: `input_value` would put model text in Sentry.
        places = sorted({_safe_place(e["loc"]) for e in error.errors()})
        raise LlmOutputInvalid(f"{model.__name__} at {', '.join(places)}") from None


def _safe_place(loc: tuple[int | str, ...]) -> str:
    """The declared field plus list positions. Past that, a string may be a key or union tag the
    model wrote, so the path stops there."""
    if not loc:
        return "(root)"
    kept = [str(loc[0])]
    for part in loc[1:]:
        if not isinstance(part, int):
            break
        kept.append(str(part))
    return ".".join(kept)


async def _drain_usage(
    chunks: AsyncGenerator[Chunk], usage: Usage | None, deadline_at: float | None
) -> Usage | None:
    """Read a provider stream to its end for the usage it reports, within the call's deadline;
    a failure or the deadline keeps what we had."""
    try:
        async with asyncio.timeout_at(deadline_at):
            async for chunk in chunks:
                if chunk.usage is not None:
                    usage = chunk.usage
    except Exception:  # the call is already ending; usage is best effort
        return usage
    return usage


def _input_text(request: LlmRequest) -> str:
    return json.dumps({"system": request.system, "messages": [m.content for m in request.messages]})


def build_gateway(
    settings: Settings,
    prompts: PromptStore | None = None,
    budget: BudgetPort | None = None,
    keys: KeyPort | None = None,
) -> LlmGateway:
    """The gateway for this process: real adapters for the keys that are set, plus `fixture`.

    With LLM_PROVIDER=fixture every role answers from the recorded replies, and no provider
    adapter is built.
    """
    config = load_llm_config()
    adapters: dict[Provider, Adapter]
    if settings.llm_provider == "fixture":
        config = with_fixture_roles(config)
        latency = settings.llm_fixture_latency_ms / 1000
        adapters = {
            "fixture": FixtureAdapter(directory=FIXTURE_REPLIES_DIR, latency_seconds=latency)
        }
    else:
        adapters = {"fixture": FixtureAdapter()}
        if settings.anthropic_api_key is not None:
            adapters["anthropic"] = AnthropicAdapter(settings.anthropic_api_key)
    return LlmGateway(
        config=config,
        prompts=prompts or PromptStore(),
        adapters=adapters,
        recorder=build_recorder(settings),
        trace_text=settings.llm_text_traced(),
        budget=budget,
        deadline_seconds=settings.llm_call_deadline_seconds,
        keys=keys,
    )
