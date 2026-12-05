"""The offline map-quality eval: reference graphs are sound, the recorded maps score above the
floor, the baseline is reported next to Synapse, and personalisation keeps the right concepts.

No network, no key, no Docker. Reference graphs live in `evals/map_quality/`; each was committed
before a generator first ran on its topic.
"""

import json

import pytest

from synapse.graph.core.map_metrics import validate_reference
from synapse.platform.llm.prompts import DEFAULT_ROOT, PromptStore
from tests.evals.map_eval import (
    ROOT,
    SYSTEMS,
    TOPICS,
    load_fixture,
    load_reference,
    render,
    run_personalisation,
    score_fixtures,
)

# What a recorded Synapse map must reach. The floor is a regression guard, not the claim.
FLOOR = {"essential_recall": 0.85, "node_precision": 0.75, "order_correctness": 0.9}


@pytest.mark.parametrize("topic", TOPICS)
def test_reference_graph_is_sound(topic: str) -> None:
    assert validate_reference(load_reference(topic)) == []


@pytest.mark.parametrize("topic", TOPICS)
def test_reference_graph_names_two_public_sources(topic: str) -> None:
    ref = load_reference(topic)
    assert len({s.url for s in ref.sources}) >= 2
    assert all(s.url.startswith("https://") for s in ref.sources)


@pytest.mark.parametrize("topic", TOPICS)
@pytest.mark.parametrize("system", SYSTEMS)
def test_fixture_is_valid_and_acyclic(topic: str, system: str) -> None:
    fixture = load_fixture(topic, system)
    assert (fixture.topic, fixture.system) == (topic, system)
    names = set(fixture.map.concepts)
    assert all(a in names and b in names for a, b in fixture.map.edges), "edge to an unlisted name"
    row = next(r for r in score_fixtures() if (r.topic, r.system) == (topic, system))
    assert row.scores.acyclic


def test_fixtures_name_an_existing_prompt_version() -> None:
    store = PromptStore(DEFAULT_ROOT)
    for topic in TOPICS:
        for system in SYSTEMS:
            prompt_id = load_fixture(topic, system).prompt
            assert store.get(prompt_id) is not None


@pytest.mark.parametrize("topic", TOPICS)
def test_synapse_fixture_meets_the_floor(topic: str) -> None:
    row = next(r for r in score_fixtures() if (r.topic, r.system) == (topic, "synapse"))
    for metric, floor in FLOOR.items():
        assert getattr(row.scores, metric) >= floor, f"{topic}: {metric}"


def test_report_has_both_systems_and_the_run_record() -> None:
    from datetime import date

    report = render(score_fixtures(), mode="offline", today=date(2026, 12, 5))
    for topic in TOPICS:
        for system in SYSTEMS:
            assert f"| {topic} | {system} | " in report
    assert "map_prerequisites@v1" in report
    assert "map_baseline@v1" in report
    assert "| fixture |" in report
    assert "2026-12-05" in report


def test_profiles_exist_for_every_topic() -> None:
    profiles = json.loads((ROOT / "profiles.json").read_text("utf-8"))
    assert set(profiles) == set(TOPICS)
    assert all(len(profiles[t]) >= 3 for t in TOPICS)


def test_personalisation_leaves_known_out_and_keeps_unknown_dependents() -> None:
    results = run_personalisation()
    assert len(results) >= 9
    failed = {(r.topic, r.profile): r.problems for r in results if r.problems}
    assert failed == {}
