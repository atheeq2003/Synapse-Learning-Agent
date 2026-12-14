"""Reduced mode: past a plan's soft cap the `large` role runs on the cheaper model, with a shorter
answer ceiling and a shorter history. Every other call is left as it was."""

import types
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from synapse.platform.llm.adapters.base import (
    Adapter,
    Chunk,
    Completion,
    LlmRequest,
    Message,
    StepCompletion,
    Usage,
)
from synapse.platform.llm.config import LlmConfig, Price, ReducedProfile, RoleSpec
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.keys import KeyPort, LearnerKey
from synapse.platform.llm.prompts import PromptStore
from synapse.platform.llm.reduced import shorten_history
from tests.llm import FakeBudget, FakeRecorder, config, write_prompt

pytestmark = pytest.mark.anyio

REDUCED = ReducedProfile(
    provider="fixture", model="fixture-small", max_output_tokens=50, max_history_messages=2
)


@pytest.fixture
def root(tmp_path: Path, schemas: types.ModuleType) -> Path:
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    write_prompt(tmp_path, "brief", 1, "Say hi briefly.", role="small")
    return tmp_path


@dataclass
class Recording:
    """An adapter that keeps every request it is given."""

    requests: list[LlmRequest] = field(default_factory=list)

    async def complete(self, request: LlmRequest) -> Completion:
        self.requests.append(request)
        return Completion("ok", Usage(input_tokens=3, output_tokens=2))

    tool_use = False

    async def complete_step(self, request: LlmRequest) -> StepCompletion:  # pragma: no cover
        raise NotImplementedError

    def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:  # pragma: no cover
        raise NotImplementedError


def _no_learner(key: SecretStr) -> Adapter:
    raise AssertionError("no learner key in this test")


def _gateway(
    root: Path,
    adapter: Recording,
    budget: FakeBudget,
    recorder: FakeRecorder,
    *,
    profile: ReducedProfile | None = REDUCED,
    keys: KeyPort | None = None,
    learner_adapter: Callable[[SecretStr], Adapter] = _no_learner,
) -> LlmGateway:
    base: LlmConfig = config().model_copy(update={"reduced": profile})
    return LlmGateway(
        config=base,
        prompts=PromptStore(root),
        adapters={"fixture": adapter},
        recorder=recorder,
        trace_text=False,
        budget=budget,
        keys=keys,
        learner_adapter=learner_adapter,
    )


async def test_a_large_call_past_the_soft_cap_runs_on_the_reduced_model(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=True), FakeRecorder()
    user = uuid4()
    result = await _gateway(root, adapter, budget, recorder).generate("plain@v1", user_id=user)

    (request,) = adapter.requests
    assert request.model == "fixture-small"
    assert request.max_tokens == REDUCED.max_output_tokens
    assert budget.reduced_asked == [user]
    assert result.model == "fixture-small"
    # The reserved hold is settled at the reduced model's price, the cost the generation recorded.
    assert budget.events == [("reserve", None), ("settle", result.cost_micro_usd)]
    assert recorder.only.info.model == "fixture-small"
    assert recorder.only.results[0].cost_micro_usd == result.cost_micro_usd > 0


async def test_under_the_soft_cap_the_call_is_unchanged(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=False), FakeRecorder()
    await _gateway(root, adapter, budget, recorder).generate("plain@v1", user_id=uuid4())

    (request,) = adapter.requests
    assert request.model == "fixture"
    assert request.max_tokens == 1024  # the prompt's own ceiling


async def test_a_small_role_call_is_never_remapped(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=True), FakeRecorder()
    await _gateway(root, adapter, budget, recorder).generate("brief@v1", user_id=uuid4())

    (request,) = adapter.requests
    assert request.model == "fixture-small"
    assert request.max_tokens == 1024  # not capped: only `large` calls are reduced


async def test_a_call_on_the_instance_account_is_never_remapped(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=True), FakeRecorder()
    await _gateway(root, adapter, budget, recorder).generate("plain@v1", shared=True)

    (request,) = adapter.requests
    assert request.model == "fixture"
    assert budget.reduced_asked == []


async def test_an_instance_without_a_reduced_profile_never_remaps(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=True), FakeRecorder()
    gw = _gateway(root, adapter, budget, recorder, profile=None)
    await gw.generate("plain@v1", user_id=uuid4())

    assert adapter.requests[0].model == "fixture"
    assert budget.reduced_asked == []


async def test_a_learners_own_key_is_never_remapped(root: Path) -> None:
    @dataclass
    class Keys:
        async def resolve(self, user_id: UUID, provider: str) -> LearnerKey:
            return LearnerKey(provider="anthropic", api_key=SecretStr("fake-key"))

    learner = Recording()
    instance = Recording()
    budget, recorder = FakeBudget(is_reduced=True), FakeRecorder()
    # Learner keys are looked up only for a provider that accepts them, so `large` is on anthropic.
    base = config()
    anthropic_large = base.model_copy(
        update={
            "roles": {**base.roles, "large": RoleSpec(provider="anthropic", model="claude-sonnet")},
            "prices": {**base.prices, "claude-sonnet": Price(input_per_mtok=0, output_per_mtok=0)},
            "reduced": REDUCED,
        }
    )
    gw = LlmGateway(
        config=anthropic_large,
        prompts=PromptStore(root),
        adapters={"fixture": instance},
        recorder=recorder,
        trace_text=False,
        budget=budget,
        keys=Keys(),
        learner_adapter=lambda key: learner,
    )
    await gw.generate("plain@v1", user_id=uuid4())

    assert instance.requests == []
    assert learner.requests[0].model == "claude-sonnet"
    assert budget.events == []  # a learner's call is not budgeted
    assert budget.reduced_asked == []


async def test_the_history_is_cut_to_the_last_messages_and_opens_on_a_learner_line(
    root: Path,
) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=True), FakeRecorder()
    history = [
        Message("user", "first"),
        Message("assistant", "reply one"),
        Message("user", "second"),
        Message("assistant", "reply two"),
        Message("user", "third"),
    ]
    await _gateway(root, adapter, budget, recorder).generate(
        "plain@v1", messages=history, user_id=uuid4()
    )

    (request,) = adapter.requests
    # The last two messages are "reply two" and "third"; the reply is dropped so it opens on the
    # learner's line.
    assert request.messages == (Message("user", "third"),)
    assert request.system is not None and "Say hi." in request.system


async def test_the_full_history_is_sent_under_the_soft_cap(root: Path) -> None:
    adapter, budget, recorder = Recording(), FakeBudget(is_reduced=False), FakeRecorder()
    history = [Message("user", "first"), Message("assistant", "reply"), Message("user", "x")]
    await _gateway(root, adapter, budget, recorder).generate(
        "plain@v1", messages=history, user_id=uuid4()
    )

    assert adapter.requests[0].messages == tuple(history)


def _history(*pairs: tuple[str, str]) -> list[Message]:
    return [Message(role, text) for role, text in pairs]  # type: ignore[arg-type]


def test_shorten_keeps_everything_when_the_history_is_short() -> None:
    messages = _history(("user", "a"), ("assistant", "b"))
    assert shorten_history(messages, keep=4) == tuple(messages)


def test_shorten_keeps_the_last_messages_from_a_learner_line() -> None:
    messages = _history(("user", "a"), ("assistant", "b"), ("user", "c"), ("assistant", "d"))
    assert shorten_history(messages, keep=3) == (messages[2], messages[3])


def test_shorten_drops_a_leading_reply_and_can_leave_nothing() -> None:
    messages = _history(("user", "a"), ("assistant", "b"))
    assert shorten_history(messages, keep=1) == ()
    assert shorten_history([], keep=3) == ()
