"""The gateway's tool step: one tool call or a final answer, on the same path as every call."""

import json
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from synapse.budget.errors import BreakerOpenError, BudgetExceededError
from synapse.platform.llm.adapters.base import LlmRequest, StepCompletion, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter, RecordedStep
from synapse.platform.llm.config import LlmConfig, RoleSpec
from synapse.platform.llm.errors import LlmProviderError, LlmToolsUnsupportedError
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.prompts import PromptStore
from synapse.platform.llm.steps import FinalAnswer, ToolCall, ToolSpec
from tests.llm import FakeBudget, FakeRecorder, config, gateway, write_prompt

pytestmark = pytest.mark.anyio

LOOKUP = ToolSpec(
    "lookup_concept",
    "Find a concept by its name.",
    {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
)
FINISH = ToolSpec("finish", "End with a short summary.", {"type": "object", "properties": {}})
SECRET = "tell-me-about-canary-concept"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_prompt(tmp_path, "pick", 1, "Pick a tool for the learner.")
    return tmp_path


class Spy(FixtureAdapter):
    """A fixture adapter that keeps every step request it is given."""

    def __init__(self, steps: dict[str, list[ToolCall | FinalAnswer]]) -> None:
        super().__init__(steps=steps)
        self.requests: list[LlmRequest] = []

    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        self.requests.append(request)
        return await super().complete_step(request)


class NoTools(FixtureAdapter):
    """An adapter that cannot make tool calls."""

    tool_use = False


class Billed:
    """A provider that answers, is billed, and then gives an answer the gateway cannot use."""

    tool_use = True

    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        raise LlmProviderError("several_tool_calls", Usage(40, 9))


class Down(FixtureAdapter):
    async def complete_step(self, request: LlmRequest) -> StepCompletion:
        raise LlmProviderError("rate_limited")


async def test_a_tool_call_comes_back_with_its_name_and_arguments(root: Path) -> None:
    recorder = FakeRecorder()
    adapter = FixtureAdapter(steps={"pick@v1": [ToolCall("lookup_concept", {"name": "rnn"})]})
    result = await gateway(root, recorder, adapter).step("pick@v1", tools=[LOOKUP, FINISH])
    assert result.outcome == ToolCall("lookup_concept", {"name": "rnn"})
    generation = recorder.only
    assert (generation.info.prompt_id, generation.info.prompt_version) == ("pick@v1", 1)
    done = generation.results[0]
    assert done.outcome == "ok"
    assert done.cost_micro_usd == result.result.cost_micro_usd


async def test_a_final_answer_comes_back_as_text(root: Path) -> None:
    adapter = FixtureAdapter(steps={"pick@v1": [FinalAnswer("Start with linear algebra.")]})
    result = await gateway(root, FakeRecorder(), adapter).step("pick@v1", tools=[LOOKUP])
    assert result.outcome == FinalAnswer("Start with linear algebra.")
    assert result.result.text == "Start with linear algebra."


async def test_the_offered_tools_reach_the_adapter_in_the_request(root: Path) -> None:
    spy = Spy({"pick@v1": [FinalAnswer("ok")]})
    await gateway(root, FakeRecorder(), spy).step("pick@v1", tools=[LOOKUP, FINISH])
    assert spy.requests[0].tools == (LOOKUP, FINISH)
    assert spy.requests[0].model == "fixture-small"


async def test_a_recorded_sequence_replays_in_order_then_runs_out(root: Path) -> None:
    steps: list[ToolCall | FinalAnswer] = [
        ToolCall("lookup_concept", {"name": "a"}),
        ToolCall("lookup_concept", {"name": "b"}),
        FinalAnswer("done"),
    ]
    gw = gateway(root, FakeRecorder(), FixtureAdapter(steps={"pick@v1": steps}))
    outcomes = [(await gw.step("pick@v1", tools=[LOOKUP])).outcome for _ in range(3)]
    assert outcomes == steps
    with pytest.raises(LlmProviderError, match="fixture_missing"):
        await gw.step("pick@v1", tools=[LOOKUP])


async def test_a_recording_file_replays_its_tool_calls_and_answer(
    root: Path, tmp_path: Path
) -> None:
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    recorded = {
        "steps": [
            {"tool": "lookup_concept", "arguments": {"name": "rnn"}},
            {"answer": "All done."},
        ]
    }
    (recordings / "pick@v1.steps.json").write_text(json.dumps(recorded), encoding="utf-8")
    gw = gateway(root, FakeRecorder(), FixtureAdapter(directory=recordings))
    first = await gw.step("pick@v1", tools=[LOOKUP])
    second = await gw.step("pick@v1", tools=[LOOKUP])
    assert first.outcome == ToolCall("lookup_concept", {"name": "rnn"})
    assert second.outcome == FinalAnswer("All done.")


def test_a_recorded_step_is_a_tool_call_or_an_answer_never_both() -> None:
    with pytest.raises(ValidationError):
        RecordedStep(tool="lookup_concept", answer="and text")
    with pytest.raises(ValidationError):
        RecordedStep()


async def test_a_step_needs_tools_and_unique_names(root: Path) -> None:
    recorder = FakeRecorder()
    gw = gateway(root, recorder, FixtureAdapter())
    with pytest.raises(ValueError, match="at least one tool"):
        await gw.step("pick@v1", tools=[])
    with pytest.raises(ValueError, match="unique"):
        await gw.step("pick@v1", tools=[LOOKUP, LOOKUP])
    assert recorder.generations == []


async def test_an_adapter_that_cannot_make_tool_calls_is_refused_before_anything_starts(
    root: Path,
) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    adapter = NoTools(steps={"pick@v1": [FinalAnswer("x")]})
    gw = gateway(root, recorder, adapter, budget=budget)
    with pytest.raises(LlmToolsUnsupportedError, match="cannot make tool calls"):
        await gw.step("pick@v1", tools=[LOOKUP], user_id=uuid4())
    assert recorder.generations == []
    assert budget.events == []


async def test_a_model_marked_without_tool_use_is_refused_before_anything_starts(
    root: Path,
) -> None:
    base = config()
    roles = {
        **base.roles,
        "small": RoleSpec(provider="fixture", model="fixture-small", tool_use=False),
    }
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = LlmGateway(
        config=LlmConfig(roles=roles, prices=base.prices),
        prompts=PromptStore(root),
        adapters={"fixture": FixtureAdapter(steps={"pick@v1": [FinalAnswer("x")]})},
        recorder=recorder,
        trace_text=False,
        budget=budget,
    )
    with pytest.raises(LlmToolsUnsupportedError):
        await gw.step("pick@v1", tools=[LOOKUP], user_id=uuid4())
    assert recorder.generations == []
    assert budget.events == []


async def test_a_tool_step_reserves_then_settles_the_cost_it_recorded(root: Path) -> None:
    budget = FakeBudget()
    adapter = FixtureAdapter(steps={"pick@v1": [ToolCall("lookup_concept", {"name": "rnn"})]})
    result = await gateway(root, FakeRecorder(), adapter, budget=budget).step(
        "pick@v1", tools=[LOOKUP], user_id=uuid4()
    )
    assert result.result.cost_micro_usd > 0
    assert budget.events == [("reserve", None), ("settle", result.result.cost_micro_usd)]


@pytest.mark.parametrize("refusal", [BudgetExceededError(date(2027, 1, 1)), BreakerOpenError()])
async def test_a_refused_reservation_stops_the_step_before_any_call(
    root: Path, refusal: Exception
) -> None:
    recorder, budget = FakeRecorder(), FakeBudget(refuse=refusal)
    spy = Spy({"pick@v1": [FinalAnswer("x")]})
    gw = gateway(root, recorder, spy, budget=budget)
    with pytest.raises(type(refusal)):
        await gw.step("pick@v1", tools=[LOOKUP], user_id=uuid4())
    assert spy.requests == []
    assert recorder.generations == []
    assert budget.events == []


async def test_a_failed_tool_step_releases_its_hold_and_records_the_error(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, Down(), budget=budget)
    with pytest.raises(LlmProviderError, match="rate_limited"):
        await gw.step("pick@v1", tools=[LOOKUP], user_id=uuid4())
    assert budget.events == [("reserve", None), ("release", None)]
    assert recorder.only.results[0].error_code == "llm_provider: rate_limited"


async def test_a_billed_but_unusable_tool_step_settles_its_cost(root: Path) -> None:
    recorder, budget = FakeRecorder(), FakeBudget()
    gw = gateway(root, recorder, Billed(), budget=budget)
    with pytest.raises(LlmProviderError, match="several_tool_calls"):
        await gw.step("pick@v1", tools=[LOOKUP], user_id=uuid4())
    cost = recorder.only.results[0].cost_micro_usd
    assert cost is not None and cost > 0
    assert budget.events == [("reserve", None), ("settle", cost)]


@pytest.mark.parametrize("trace_text", [False, True])
async def test_the_tool_call_reaches_the_recorder_only_when_text_is_traced(
    root: Path, trace_text: bool
) -> None:
    recorder = FakeRecorder()
    adapter = FixtureAdapter(steps={"pick@v1": [ToolCall("lookup_concept", {"name": SECRET})]})
    await gateway(root, recorder, adapter, trace_text=trace_text).step("pick@v1", tools=[LOOKUP])
    shown = recorder.only.results[0].output_text
    if trace_text:
        assert json.loads(shown or "{}") == {
            "tool": "lookup_concept",
            "arguments": {"name": SECRET},
        }
    else:
        assert shown is None
