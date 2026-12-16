"""The `fixture` provider: every role answers from config/llm-fixtures, through the real prompts."""

import graphlib
import json
import time
from pathlib import Path

import pytest

from synapse.graph.core.build import Prerequisites
from synapse.graph.core.senses import TopicSenses
from synapse.platform.llm.adapters.base import LlmRequest, Message
from synapse.platform.llm.adapters.fixture import FixtureAdapter, KeyedReplies
from synapse.platform.llm.config import (
    DEFAULT_PRICES_FILE,
    DEFAULT_ROLES_FILE,
    FIXTURE_REPLIES_DIR,
    load_llm_config,
    with_fixture_roles,
)
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.gateway import build_gateway
from synapse.platform.llm.prompts import PromptStore
from synapse.platform.settings import load_settings

pytestmark = pytest.mark.anyio

MARKER = "The concept to list prerequisites for:"


def request(prompt_id: str, text: str) -> LlmRequest:
    return LlmRequest(
        model="fixture",
        system=None,
        messages=(Message("user", text),),
        max_tokens=100,
        prompt_id=prompt_id,
    )


def quoted_concept(name: str) -> str:
    return f'{MARKER}\n<data name="concept">\n{name}\n</data>\n\nConcepts already on the map:'


async def test_keyed_reply_is_chosen_by_the_quoted_value_after_the_marker(tmp_path: Path) -> None:
    (tmp_path / "demo@v1.json").write_text(
        json.dumps({"marker": MARKER, "replies": {"Derivative": {"prerequisites": []}}}),
        encoding="utf-8",
    )
    adapter = FixtureAdapter(directory=tmp_path)
    completion = await adapter.complete(request("demo@v1", quoted_concept("Derivative")))
    assert json.loads(completion.text) == {"prerequisites": []}


async def test_keyed_reply_uses_the_default_for_an_unlisted_value(tmp_path: Path) -> None:
    (tmp_path / "demo@v1.json").write_text(
        json.dumps({"marker": MARKER, "replies": {}, "default": {"prerequisites": []}}),
        encoding="utf-8",
    )
    completion = await FixtureAdapter(directory=tmp_path).complete(
        request("demo@v1", quoted_concept("Anything"))
    )
    assert json.loads(completion.text) == {"prerequisites": []}


def test_keyed_reply_without_a_match_or_default_is_missing() -> None:
    keyed = KeyedReplies(marker=MARKER, replies={"A": "x"})
    with pytest.raises(LlmProviderError):
        keyed.reply_for(quoted_concept("B"))


def test_the_marker_must_be_in_the_prompt() -> None:
    keyed = KeyedReplies(marker=MARKER, replies={"A": "x"}, default="fallback")
    assert keyed.reply_for("no marker here") == "fallback"


async def test_plain_text_reply_still_comes_from_the_file(tmp_path: Path) -> None:
    (tmp_path / "plain@v1.txt").write_text("hello", encoding="utf-8")
    completion = await FixtureAdapter(directory=tmp_path).complete(request("plain@v1", "hi"))
    assert completion.text == "hello"


def shipped_outputs() -> list[tuple[str, str]]:
    return [
        (path.name.removesuffix(".txt"), path.read_text(encoding="utf-8"))
        for path in sorted(FIXTURE_REPLIES_DIR.glob("*.txt"))
    ]


@pytest.mark.parametrize(("prompt_id", "text"), shipped_outputs())
def test_every_shipped_text_reply_parses_into_its_prompt_schema(prompt_id: str, text: str) -> None:
    prompt = PromptStore().get(prompt_id)
    if prompt.meta.output_schema is None:  # a prose reply, such as the tutor's
        assert text.strip(), "a prose reply is not empty"
        return
    prompt.output_model().model_validate_json(text)


def test_the_shipped_map_replies_form_an_acyclic_closed_map() -> None:
    PromptStore().get("map_prerequisites@v1")  # the prompt the replies answer must exist
    data = json.loads((FIXTURE_REPLIES_DIR / "map_prerequisites@v1.json").read_text("utf-8"))
    graph: dict[str, set[str]] = {}
    for concept, reply in data["replies"].items():
        parsed = Prerequisites.model_validate(reply)
        graph[concept] = {item.name for item in parsed.prerequisites}
    named = {name for prereqs in graph.values() for name in prereqs}
    assert named <= set(graph), "every named prerequisite has its own reply"
    graphlib.TopologicalSorter(graph).prepare()  # raises CycleError on a cycle
    assert "Gradient Descent" in graph


def test_fixture_mode_puts_every_role_on_the_fixture_provider() -> None:
    config = with_fixture_roles(load_llm_config(DEFAULT_ROLES_FILE, DEFAULT_PRICES_FILE))
    for role in ("large", "small"):
        assert (config.spec(role).provider, config.spec(role).model) == ("fixture", "fixture")
    assert config.price("fixture").input_per_mtok == 0


async def test_fixture_gateway_answers_the_map_prompt_from_the_shipped_replies(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("LLM_PROVIDER", "fixture")
    gateway = build_gateway(load_settings())
    result = await gateway.generate(
        "map_prerequisites@v1",
        {"topic": "Gradient Descent", "concept": "Derivative", "known": "Gradient Descent"},
        role="large",
    )
    parsed = Prerequisites.model_validate_json(result.text)
    assert [item.name for item in parsed.prerequisites] == ["Function"]


def test_echo_names_a_topic_the_fixture_has_never_seen() -> None:
    keyed = KeyedReplies(
        marker="Topic:",
        replies={},
        echo={"senses": [{"name": "$value", "description": "A study topic."}]},
    )
    text = keyed.reply_for('Topic:\n<data name="topic">\nLoad Topic 7\n</data>')
    senses = TopicSenses.model_validate_json(text)
    assert [sense.name for sense in senses.senses] == ["Load Topic 7"]


def test_shipped_topic_replies_parse_for_the_known_and_an_unknown_topic() -> None:
    raw = (FIXTURE_REPLIES_DIR / "topic_normalise@v1.json").read_text(encoding="utf-8")
    keyed = KeyedReplies.model_validate_json(raw)
    known = TopicSenses.model_validate_json(
        keyed.reply_for('Topic:\n<data name="topic">\ngradient descent\n</data>')
    )
    assert known.senses[0].name == "Gradient Descent"
    unknown = TopicSenses.model_validate_json(
        keyed.reply_for('Topic:\n<data name="topic">\nLoad Topic 8\n</data>')
    )
    assert unknown.senses[0].name == "Load Topic 8"


async def test_latency_delays_each_reply(tmp_path: Path) -> None:
    (tmp_path / "plain@v1.txt").write_text("hello", encoding="utf-8")
    adapter = FixtureAdapter(directory=tmp_path, latency_seconds=0.2)
    started = time.monotonic()
    completion = await adapter.complete(request("plain@v1", "hi"))
    assert completion.text == "hello"
    assert time.monotonic() - started >= 0.18


async def test_no_latency_by_default(tmp_path: Path) -> None:
    (tmp_path / "plain@v1.txt").write_text("hello", encoding="utf-8")
    started = time.monotonic()
    await FixtureAdapter(directory=tmp_path).complete(request("plain@v1", "hi"))
    assert time.monotonic() - started < 0.1
