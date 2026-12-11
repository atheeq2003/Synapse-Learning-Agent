"""The offline map-quality eval: reference graphs are sound, the recorded maps score above the
floor, the baseline is reported next to Synapse, and personalisation keeps the right concepts.

No network, no key, no Docker. Reference graphs live in `evals/map_quality/`; each was committed
before a generator first ran on its topic.
"""

import json
from datetime import date

import pytest

from synapse.graph.core.map_metrics import validate_reference
from synapse.platform.llm.prompts import DEFAULT_ROOT, PromptStore
from tests.evals.map_eval import (
    ROOT,
    SYSTEMS,
    TOPICS,
    headline,
    load_fixture,
    load_reference,
    recorded_topics,
    render,
    run_personalisation,
    score_fixtures,
)

RECORDED = recorded_topics()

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


@pytest.mark.parametrize("topic", RECORDED)
@pytest.mark.parametrize("system", SYSTEMS)
def test_fixture_is_valid_and_acyclic(topic: str, system: str) -> None:
    fixture = load_fixture(topic, system)
    assert (fixture.topic, fixture.system) == (topic, system)
    names = set(fixture.map.concepts)
    assert all(a in names and b in names for a, b in fixture.map.edges), "edge to an unlisted name"
    row = next(r for r in score_fixtures() if (r.topic, r.system) == (topic, system))
    assert row.scores is not None
    assert row.scores.acyclic


def test_fixtures_name_an_existing_prompt_version() -> None:
    store = PromptStore(DEFAULT_ROOT)
    for topic in RECORDED:
        for system in SYSTEMS:
            prompt_id = load_fixture(topic, system).prompt
            assert store.get(prompt_id) is not None


@pytest.mark.parametrize("topic", RECORDED)
def test_synapse_fixture_meets_the_floor(topic: str) -> None:
    row = next(r for r in score_fixtures() if (r.topic, r.system) == (topic, "synapse"))
    for metric, floor in FLOOR.items():
        assert getattr(row.scores, metric) >= floor, f"{topic}: {metric}"


def test_report_has_all_six_topics_and_both_systems() -> None:
    from datetime import date

    report = render(score_fixtures(), mode="offline", today=date(2026, 12, 5))
    assert len(TOPICS) == 6
    for topic in TOPICS:
        for system in SYSTEMS:
            assert f"| {topic} | {system} | " in report


def test_unrecorded_topics_are_pending_and_not_scored() -> None:
    rows = score_fixtures()
    for row in rows:
        if row.topic not in RECORDED:
            assert row.scores is None, row.topic
            assert row.model == "pending"
    report = render(rows, mode="offline", today=date(2026, 12, 11))
    assert "| transformers | synapse |" in report
    assert "transformers / baseline: pending (no recording)" in report


def test_headline_counts_only_recorded_topics() -> None:
    rows = score_fixtures()
    text = headline(rows)
    assert f"of {len(RECORDED)} recorded topics" in text
    assert "(6 topics in all" in text


def test_headline_is_empty_of_wins_when_nothing_is_recorded() -> None:
    rows = [r for r in score_fixtures() if r.scores is None]
    assert headline(rows).startswith("Synapse beats the baseline on essential recall for 0 of 0")


def test_report_has_the_run_record() -> None:
    from datetime import date

    report = render(score_fixtures(), mode="offline", today=date(2026, 12, 5))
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
