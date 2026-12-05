import json
import types
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.platform.llm.adapters.base import Chunk, Completion, LlmRequest, Message, Usage
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import (
    LlmConfigError,
    LlmOutputInvalid,
    LlmPromptError,
    LlmProviderError,
)
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.langfuse import NoopRecorder
from synapse.platform.llm.prompts import PromptStore
from tests.llm import GOOD_SCHEMA, Facts, FakeRecorder, Graded, Tags, config, gateway, write_prompt
from tests.telemetry import LogCapture

pytestmark = pytest.mark.anyio

GOOD = json.dumps({"title": "T", "points": ["a", "b"]})
SECRET_TEXT = "tell-me-about-canary-topic"


@pytest.fixture
def root(tmp_path: Path, schemas: types.ModuleType) -> Path:
    write_prompt(tmp_path, "facts", 1, "Give facts about {{topic}}.", schema=GOOD_SCHEMA)
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    write_prompt(tmp_path, "graded", 1, "Grade it.", schema="synapse.fake_schemas.Graded")
    write_prompt(tmp_path, "tags", 1, "Tag it.", schema="synapse.fake_schemas.Tags")
    return tmp_path


class Failing:
    """An adapter that always fails the way a provider does."""

    async def complete(self, request: LlmRequest) -> Completion:
        raise LlmProviderError("rate_limited")

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        yield Chunk(text="part")
        raise LlmProviderError("unavailable")


class Surprising:
    async def complete(self, request: LlmRequest) -> Completion:
        raise ValueError(SECRET_TEXT)

    def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        raise NotImplementedError


async def test_structured_returns_a_validated_model_and_records_the_prompt_version(
    root: Path,
) -> None:
    recorder = FakeRecorder()
    adapter = FixtureAdapter({"facts@v1": GOOD})
    result = await gateway(root, recorder, adapter).structured(
        Facts, "facts@v1", {"topic": "rust"}, user_ref="ref-1"
    )
    assert result.value == Facts(title="T", points=["a", "b"])
    assert (result.result.prompt_id, result.result.model) == ("facts@v1", "fixture-small")
    generation = recorder.only
    assert generation.info.prompt_id == "facts@v1"
    assert generation.info.prompt_version == 1
    assert (generation.info.role, generation.info.model) == ("small", "fixture-small")
    assert generation.info.user_ref == "ref-1"
    done = generation.results[0]
    assert done.outcome == "ok"
    assert done.usage is not None
    assert done.usage.output_tokens > 0
    assert done.cost_micro_usd == result.result.cost_micro_usd


async def test_cost_comes_from_the_price_table(root: Path) -> None:
    recorder = FakeRecorder()
    result = await gateway(root, recorder, FixtureAdapter({"plain@v1": "x" * 40})).generate(
        "plain@v1"
    )
    usage = result.usage
    # `plain` uses the large role: fixture, 2 and 10 USD per million tokens.
    assert result.cost_micro_usd == -(
        -(usage.input_tokens * 2_000_000 + usage.output_tokens * 10_000_000) // 1_000_000
    )
    assert (usage.input_tokens, usage.output_tokens) == (2, 10)
    assert result.cost_micro_usd == 104


async def test_role_override_picks_the_other_model(root: Path) -> None:
    recorder = FakeRecorder()
    result = await gateway(root, recorder, FixtureAdapter({"plain@v1": "ok"})).generate(
        "plain@v1", role="small"
    )
    assert result.model == "fixture-small"
    assert recorder.only.info.role == "small"


async def test_fenced_json_is_accepted(root: Path) -> None:
    adapter = FixtureAdapter({"facts@v1": f"```json\n{GOOD}\n```"})
    result = await gateway(root, FakeRecorder(), adapter).structured(
        Facts, "facts@v1", {"topic": "x"}
    )
    assert result.value.title == "T"


@pytest.mark.parametrize(
    ("answer", "where"),
    [
        ('{"title": "T"}', "points"),
        ('{"title": 3, "points": []}', "title"),
        ('{"title": "T", "points": [1]}', "points.0"),
        ("not json at all", "(root)"),
        ("", "(root)"),
    ],
)
async def test_invalid_output_is_rejected_with_paths_only(
    root: Path, answer: str, where: str
) -> None:
    recorder = FakeRecorder()
    adapter = FixtureAdapter({"facts@v1": answer})
    with pytest.raises(LlmOutputInvalid) as caught:
        await gateway(root, recorder, adapter).structured(Facts, "facts@v1", {"topic": "x"})
    assert where in str(caught.value)
    assert answer.strip() == "" or answer not in str(caught.value)
    assert caught.value.__cause__ is None
    done = recorder.only.results[0]
    assert done.outcome == "error"
    assert done.error_code is not None
    assert done.error_code.startswith("llm_output_invalid")
    # The call was paid for even though the answer was no good.
    assert done.usage is not None
    assert done.cost_micro_usd is not None


async def test_structured_refuses_a_model_the_prompt_does_not_declare(root: Path) -> None:
    recorder = FakeRecorder()
    with pytest.raises(LlmPromptError, match="output schema is not Graded"):
        await gateway(root, recorder, FixtureAdapter({"facts@v1": GOOD})).structured(
            Graded, "facts@v1", {"topic": "x"}
        )
    assert recorder.only.results[0].outcome == "error"


async def test_structured_refuses_a_schema_with_state_fields(root: Path) -> None:
    with pytest.raises(LlmPromptError, match="forbidden fields"):
        await gateway(root, FakeRecorder(), FixtureAdapter({"graded@v1": "{}"})).structured(
            Graded, "graded@v1"
        )


async def test_provider_error_is_recorded_and_carries_no_provider_text(root: Path) -> None:
    recorder = FakeRecorder()
    with pytest.raises(LlmProviderError) as caught:
        await gateway(root, recorder, Failing()).generate("plain@v1")
    assert str(caught.value) == "llm_provider: rate_limited"
    done = recorder.only.results[0]
    assert (done.outcome, done.error_code, done.usage, done.cost_micro_usd) == (
        "error",
        "llm_provider: rate_limited",
        None,
        None,
    )


async def test_unexpected_error_is_recorded_by_class_only_and_raised_without_its_text(
    root: Path,
) -> None:
    recorder = FakeRecorder()
    with pytest.raises(LlmProviderError) as caught:
        await gateway(root, recorder, Surprising()).generate("plain@v1")
    assert str(caught.value) == "llm_provider: unexpected"
    assert SECRET_TEXT not in repr(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    code = recorder.only.results[0].error_code
    assert code == "unexpected: ValueError"
    assert SECRET_TEXT not in str(code)


async def test_a_truncated_answer_is_an_error_but_still_costs(root: Path) -> None:
    class Truncated:
        async def complete(self, request: LlmRequest) -> Completion:
            raise LlmProviderError("truncated", Usage(100, 50))

        def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
            raise NotImplementedError

    recorder = FakeRecorder()
    with pytest.raises(LlmProviderError, match="truncated"):
        await gateway(root, recorder, Truncated()).generate("plain@v1")
    done = recorder.only.results[0]
    assert done.error_code == "llm_provider: truncated"
    assert done.usage == Usage(100, 50)
    assert done.cost_micro_usd == 700


async def test_a_failed_call_marks_its_span_as_an_error(
    root: Path, spans: InMemorySpanExporter
) -> None:
    from opentelemetry.trace import StatusCode

    with pytest.raises(LlmProviderError):
        await gateway(root, FakeRecorder(), Failing()).generate("plain@v1")
    await gateway(root, FakeRecorder(), FixtureAdapter({"plain@v1": "ok"})).generate("plain@v1")
    failed, ok = [s for s in spans.get_finished_spans() if s.name == "llm.call"]
    assert failed.status.status_code == StatusCode.ERROR
    assert ok.status.status_code == StatusCode.UNSET


async def test_invalid_output_paths_stop_before_keys_the_model_wrote(root: Path) -> None:
    answer = json.dumps({"labels": {"canary-key-the-model-chose": "not a number"}})
    recorder = FakeRecorder()
    with pytest.raises(LlmOutputInvalid) as caught:
        await gateway(root, recorder, FixtureAdapter({"tags@v1": answer})).structured(
            Tags, "tags@v1"
        )
    assert str(caught.value) == "llm_output_invalid: Tags at labels"
    assert "canary" not in str(recorder.only.results[0].error_code)


async def test_stream_yields_text_then_one_result_and_one_generation(root: Path) -> None:
    recorder = FakeRecorder()
    text = "streamed answer that is longer than one chunk"
    gw = gateway(root, recorder, FixtureAdapter({"plain@v1": text}))
    pieces = [piece async for piece in gw.stream("plain@v1")]
    assert "".join(p.text for p in pieces) == text
    final = pieces[-1].done
    assert final is not None
    assert final.text == text
    assert all(p.done is None for p in pieces[:-1])
    done = recorder.only.results[0]
    assert done.outcome == "ok"
    assert done.cost_micro_usd == final.cost_micro_usd


async def test_stream_closed_early_still_records_the_generation_with_its_usage(
    root: Path,
) -> None:
    recorder = FakeRecorder()
    gw = gateway(root, recorder, FixtureAdapter({"plain@v1": "x" * 100}))
    stream = gw.stream("plain@v1")
    first = await anext(stream)
    assert first.text
    await stream.aclose()
    done = recorder.only.results[0]
    assert (done.outcome, done.error_code) == ("error", "cancelled")
    # The provider bills what it generated, so the usage is read on and recorded.
    assert done.usage is not None
    assert done.usage.output_tokens > 0
    assert done.cost_micro_usd is not None


class Watched:
    """A streaming adapter that notes when its generator is closed."""

    def __init__(self) -> None:
        self.closed = False

    async def complete(self, request: LlmRequest) -> Completion:
        raise NotImplementedError

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
        try:
            yield Chunk(text="one")
            yield Chunk(text="two")
            yield Chunk(usage=Usage(3, 3))
        finally:
            self.closed = True


async def test_a_stream_that_fails_in_the_consumer_closes_the_provider_stream(
    root: Path,
) -> None:
    adapter = Watched()
    recorder = FakeRecorder()
    stream = gateway(root, recorder, adapter).stream("plain@v1")
    assert (await anext(stream)).text == "one"
    assert not adapter.closed
    with pytest.raises(LlmProviderError, match="unexpected"):
        await stream.athrow(RuntimeError("consumer gave up"))
    assert adapter.closed
    assert recorder.only.results[0].error_code == "unexpected: RuntimeError"


async def test_stream_error_keeps_what_was_known(root: Path) -> None:
    recorder = FakeRecorder()
    stream = gateway(root, recorder, Failing()).stream("plain@v1")
    assert (await anext(stream)).text == "part"
    with pytest.raises(LlmProviderError):
        await anext(stream)
    assert recorder.only.results[0].error_code == "llm_provider: unavailable"


async def test_messages_make_the_prompt_the_system_text(root: Path) -> None:
    seen: list[LlmRequest] = []

    class Spy(FixtureAdapter):
        async def complete(self, request: LlmRequest) -> Completion:
            seen.append(request)
            return await super().complete(request)

    gw = gateway(root, FakeRecorder(), Spy({"plain@v1": "ok"}))
    await gw.generate("plain@v1")
    await gw.generate("plain@v1", messages=[Message("user", "hello")])
    assert (seen[0].system, seen[0].messages) == (None, (Message("user", "Say hi."),))
    assert (seen[1].system, seen[1].messages) == ("Say hi.", (Message("user", "hello"),))
    assert seen[0].max_tokens == 1024


async def test_missing_provider_adapter_is_a_config_error(
    root: Path, spans: InMemorySpanExporter
) -> None:
    recorder = FakeRecorder()
    gw = LlmGateway(
        config=config(),
        prompts=PromptStore(root),
        adapters={},
        recorder=recorder,
        trace_text=False,
    )
    with pytest.raises(LlmConfigError, match="provider fixture is not set up"):
        await gw.generate("plain@v1")
    # Refused before a span or a Langfuse generation starts.
    assert recorder.generations == []
    assert [s for s in spans.get_finished_spans() if s.name == "llm.call"] == []


@pytest.mark.parametrize(("trace_text", "expect_text"), [(False, False), (True, True)])
async def test_text_reaches_the_recorder_only_when_allowed(
    root: Path, trace_text: bool, expect_text: bool
) -> None:
    recorder = FakeRecorder()
    adapter = FixtureAdapter({"facts@v1": GOOD})
    gw = gateway(root, recorder, adapter, trace_text=trace_text)
    await gw.structured(Facts, "facts@v1", {"topic": SECRET_TEXT})
    done = recorder.only.results[0]
    assert (done.input_text is not None) is expect_text
    assert (done.output_text is not None) is expect_text
    if expect_text:
        assert SECRET_TEXT in str(done.input_text)
        assert done.output_text == GOOD
    # Metadata is there either way.
    assert done.usage is not None
    assert recorder.only.info.prompt_id == "facts@v1"


async def test_no_text_in_logs_or_spans(
    root: Path, logs: LogCapture, spans: InMemorySpanExporter
) -> None:
    adapter = FixtureAdapter({"facts@v1": GOOD})
    await gateway(root, FakeRecorder(), adapter, trace_text=True).structured(
        Facts, "facts@v1", {"topic": SECRET_TEXT}, user_ref="ref-9"
    )
    with pytest.raises(LlmProviderError):
        await gateway(root, FakeRecorder(), Failing()).generate("plain@v1")
    events = logs.events("llm_call")
    assert [e["outcome"] for e in events] == ["ok", "error"]
    assert events[0]["prompt_id"] == "facts@v1"
    assert events[0]["model"] == "fixture-small"
    assert events[0]["cost_micro_usd"] is not None
    assert SECRET_TEXT not in logs.text
    assert GOOD not in logs.text
    finished = [s for s in spans.get_finished_spans() if s.name == "llm.call"]
    assert len(finished) == 2
    attributes = dict(finished[0].attributes or {})
    assert attributes["llm.prompt_id"] == "facts@v1"
    assert attributes["llm.outcome"] == "ok"
    assert SECRET_TEXT not in json.dumps(
        {str(k): str(v) for s in finished for k, v in (s.attributes or {}).items()}
    )


async def test_recorder_gets_the_trace_id_of_the_current_span(
    root: Path, spans: InMemorySpanExporter
) -> None:
    from opentelemetry import trace

    recorder = FakeRecorder()
    with trace.get_tracer("test").start_as_current_span("outer") as outer:
        await gateway(root, recorder, FixtureAdapter({"plain@v1": "ok"})).generate("plain@v1")
    assert recorder.only.info.trace_id == f"{outer.get_span_context().trace_id:032x}"


async def test_unknown_prompt_fails_before_any_call(root: Path) -> None:
    recorder = FakeRecorder()
    with pytest.raises(LlmPromptError):
        await gateway(root, recorder, FixtureAdapter()).generate("nope@v1")
    assert recorder.generations == []


async def test_fixture_adapter_without_a_recording_fails_clearly(root: Path) -> None:
    with pytest.raises(LlmProviderError, match="fixture_missing"):
        await gateway(root, FakeRecorder(), FixtureAdapter()).generate("plain@v1")


async def test_fixture_adapter_reads_recordings_from_a_folder(root: Path, tmp_path: Path) -> None:
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "plain@v1.txt").write_text("from a file", encoding="utf-8")
    result = await gateway(root, FakeRecorder(), FixtureAdapter(directory=recordings)).generate(
        "plain@v1"
    )
    assert result.text == "from a file"


async def test_usage_is_unknown_when_a_stream_ends_without_it(root: Path) -> None:
    class NoUsage:
        async def complete(self, request: LlmRequest) -> Completion:
            return Completion("x", Usage(1, 1))

        async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:
            yield Chunk(text="x")

    recorder = FakeRecorder()
    with pytest.raises(LlmOutputInvalid, match="without usage"):
        _ = [p async for p in gateway(root, recorder, NoUsage()).stream("plain@v1")]
    assert recorder.only.results[0].outcome == "error"


def test_build_gateway_wires_the_adapters_for_the_keys_that_are_set(
    env: pytest.MonkeyPatch,
) -> None:
    from synapse.platform.llm.gateway import build_gateway
    from synapse.platform.llm.langfuse import LangfuseRecorder
    from synapse.platform.settings import load_settings

    plain = build_gateway(load_settings())
    assert set(plain.adapters) == {"fixture"}
    assert isinstance(plain.recorder, NoopRecorder)
    assert plain.trace_text is False
    assert plain.config.spec("large").provider == "anthropic"
    assert plain.deadline_seconds == 300  # the setting reaches the gateway

    env.setenv("LLM_CALL_DEADLINE_SECONDS", "60")
    assert build_gateway(load_settings()).deadline_seconds == 60
    env.delenv("LLM_CALL_DEADLINE_SECONDS")

    env.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1")
    env.setenv("LLM_TRACE_CONTENT", "true")
    full = build_gateway(load_settings())
    assert set(full.adapters) == {"fixture", "anthropic"}
    assert isinstance(full.recorder, LangfuseRecorder)
    assert full.trace_text is True
