"""The mastery score in fixed point: one unit test per signal, the graph step, and exact replay
Pure: no database, no clock."""

from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from synapse.learning import config as mastery_config
from synapse.learning.core.mastery import (
    DIFFICULTIES,
    SCALE,
    SIGNAL_OF,
    SIGNALS,
    MasteryEvent,
    Rules,
    graph_fingerprint,
    prerequisite_map,
    replay,
    step,
)

EVEN = {"easy": 800_000, "medium": SCALE, "hard": 1_200_000}


def cid(n: int) -> UUID:
    return UUID(int=n + 1)


def rules(weights: dict[str, int] | None = None, difficulty: dict[str, int] | None = None) -> Rules:
    base = dict.fromkeys(SIGNALS, 600_000)
    return Rules(
        version="test",
        weights={**base, **(weights or {})},
        difficulty=difficulty or dict(EVEN),
    )


def event(
    seq: int,
    concept: int,
    kind: str,
    *,
    passed: bool = True,
    difficulty: str = "medium",
) -> MasteryEvent:
    return MasteryEvent(seq, cid(concept), kind, passed, difficulty, graph_version=1)


# c2 needs c1, c1 needs c0; c9 stands alone.
GRAPH = prerequisite_map([(cid(0), cid(1)), (cid(1), cid(2))])


@pytest.mark.parametrize("kind", sorted(k for k in SIGNAL_OF if k != "downstream_mistake"))
def test_a_pass_on_each_signal_moves_the_score_by_its_weight(kind: str) -> None:
    signal = SIGNAL_OF[kind]
    weight = 250_000 + 10_000 * sorted(SIGNALS).index(signal)
    r = rules({signal: weight})
    changed = step({}, event(1, 0, kind), r, GRAPH)
    assert changed == {cid(0): weight}


@pytest.mark.parametrize("kind", sorted(k for k in SIGNAL_OF if k != "downstream_mistake"))
def test_a_fail_on_each_signal_lowers_a_full_score_by_its_weight(kind: str) -> None:
    signal = SIGNAL_OF[kind]
    weight = 250_000 + 10_000 * sorted(SIGNALS).index(signal)
    r = rules({signal: weight})
    changed = step({cid(0): SCALE}, event(1, 0, kind, passed=False), r, GRAPH)
    assert changed == {cid(0): SCALE - weight}


def test_two_passes_use_exact_fixed_point_steps() -> None:
    r = rules({"verification": 600_000})
    first = step({}, event(1, 0, "check_answer"), r, GRAPH)
    second = step(first, event(2, 0, "check_answer"), r, GRAPH)
    # 600000, then 600000 + (1000000 - 600000) * 600000 // 1000000 = 840000
    assert first == {cid(0): 600_000}
    assert second == {cid(0): 840_000}


def test_a_memory_edit_never_moves_a_score() -> None:
    assert step({cid(0): 500_000}, event(1, 0, "memory_edit", passed=False), rules(), GRAPH) == {}


def test_a_zero_weight_changes_nothing() -> None:
    r = rules({"probe": 0})
    assert step({}, event(1, 0, "probe"), r, GRAPH) == {}


def test_difficulty_scales_the_step() -> None:
    r = rules({"verification": 600_000})
    hard = step({}, event(1, 0, "check_answer", difficulty="hard"), r, GRAPH)
    easy = step({}, event(1, 0, "check_answer", difficulty="easy"), r, GRAPH)
    assert hard == {cid(0): 720_000}  # 600000 * 1.2
    assert easy == {cid(0): 480_000}  # 600000 * 0.8


def test_a_step_never_leaves_the_scale() -> None:
    r = rules({"explain_back": SCALE}, {"easy": SCALE, "medium": SCALE, "hard": SCALE})
    assert step({cid(0): SCALE}, event(1, 0, "explain_back"), r, GRAPH) == {}
    assert step({cid(0): 0}, event(1, 0, "explain_back", passed=False), r, GRAPH) == {}


def test_a_downstream_mistake_lowers_prerequisites_through_the_graph_only() -> None:
    r = rules({"downstream_mistake": 500_000})
    scores = {cid(0): 600_000, cid(1): 600_000, cid(2): 600_000, cid(9): 600_000}
    changed = step(scores, event(1, 2, "downstream_mistake", passed=False), r, GRAPH)
    assert changed == {cid(0): 300_000, cid(1): 300_000}


def test_a_downstream_mistake_is_never_a_pass() -> None:
    with pytest.raises(ValueError):
        step({}, event(1, 2, "downstream_mistake", passed=True), rules(), GRAPH)


def test_an_inferred_pass_is_one_explicit_row_per_prerequisite() -> None:
    r = rules({"inferred_pass": 400_000})
    scores: dict[UUID, int] = {}
    for seq, concept in enumerate([0, 1], start=1):
        scores.update(step(scores, event(seq, concept, "inferred_pass"), r, GRAPH))
    assert scores == {cid(0): 400_000, cid(1): 400_000}


def test_replay_applies_events_in_seq_order_whatever_order_they_arrive_in() -> None:
    r = rules({"verification": 600_000, "downstream_mistake": 500_000})
    events = [
        event(2, 1, "check_answer"),
        event(1, 0, "check_answer", passed=False),
        event(3, 2, "downstream_mistake", passed=False),
    ]
    snapshots = {1: GRAPH}
    expected = replay(sorted(events, key=lambda e: e.seq), r, snapshots)
    assert replay(events, r, snapshots) == expected
    # c0 had no score when c2's mistake arrived, so only c1 (c2's direct prerequisite) moved.
    assert expected == {cid(1): 300_000}


def test_replay_uses_the_snapshot_of_each_events_graph_version() -> None:
    r = rules({"downstream_mistake": 500_000})
    old = prerequisite_map([(cid(0), cid(2))])
    new = prerequisite_map([(cid(1), cid(2))])
    events = [
        MasteryEvent(1, cid(0), "check_answer", True, "medium", graph_version=10),
        MasteryEvent(2, cid(2), "downstream_mistake", False, "medium", graph_version=20),
    ]
    scores = replay(events, r, {10: old, 20: new})
    # Under the version 20 graph, cid(2) needs only cid(1), which has no score: cid(0) is kept.
    # Under the version 10 graph it would have been lowered to 300000.
    assert scores == {cid(0): 600_000}


def test_replay_refuses_a_version_without_a_snapshot() -> None:
    with pytest.raises(KeyError):
        replay([event(1, 0, "check_answer")], rules(), {})


def test_the_real_weights_put_strong_signals_above_weak_ones() -> None:
    weights = mastery_config.current().weights
    assert weights["chat_signal"] < weights["self_report"] < weights["inferred_pass"]
    assert weights["inferred_pass"] < weights["verification"] <= weights["explain_back"]
    assert weights["downstream_mistake"] >= weights["inferred_pass"]


def test_rules_reject_missing_signals_and_out_of_range_weights() -> None:
    with pytest.raises(ValueError):
        Rules("x", {"probe": 1}, dict(EVEN))
    with pytest.raises(ValueError):
        Rules("x", {**dict.fromkeys(SIGNALS, 1), "probe": SCALE + 1}, dict(EVEN))
    with pytest.raises(ValueError):
        Rules("x", dict.fromkeys(SIGNALS, 1), {"easy": 1, "medium": 1})
    assert set(DIFFICULTIES) == {"easy", "medium", "hard"}


def test_the_graph_fingerprint_changes_exactly_with_the_edges() -> None:
    edges = [(cid(0), cid(1)), (cid(1), cid(2))]
    assert graph_fingerprint(edges) == graph_fingerprint(reversed(edges))
    assert graph_fingerprint(edges) != graph_fingerprint([*edges, (cid(0), cid(2))])
    assert graph_fingerprint([]) >= 1


NODES = st.integers(min_value=0, max_value=5)
KINDS = st.sampled_from([*sorted(SIGNAL_OF), "memory_edit"])


@st.composite
def event_logs(draw: st.DrawFn) -> list[MasteryEvent]:
    count = draw(st.integers(min_value=0, max_value=30))
    logs = []
    for seq in range(1, count + 1):
        kind = draw(KINDS)
        passed = draw(st.booleans()) if kind != "downstream_mistake" else False
        logs.append(
            MasteryEvent(
                seq=seq,
                concept_id=cid(draw(NODES)),
                kind=kind,
                passed=passed,
                difficulty=draw(st.sampled_from(sorted(DIFFICULTIES))),
                graph_version=1,
            )
        )
    return logs


@st.composite
def dags(draw: st.DrawFn) -> dict[UUID, set[UUID]]:
    pairs = draw(st.lists(st.tuples(NODES, NODES), max_size=12))
    return prerequisite_map((cid(a), cid(b)) for a, b in pairs if a < b)


@settings(max_examples=300, deadline=None)
@given(logs=event_logs(), graph=dags(), data=st.data())
def test_a_random_log_replays_to_the_scores_it_stored(
    logs: list[MasteryEvent], graph: dict[UUID, set[UUID]], data: st.DataObject
) -> None:
    """The stored scores are the step-by-step scores; the replay of the same log gives them back,
    whatever order the log is read in."""
    r = mastery_config.current()
    stored: dict[UUID, int] = {}
    for item in sorted(logs, key=lambda e: e.seq):
        stored.update(step(stored, item, r, graph))
    stored = {concept: score for concept, score in stored.items() if score}
    shuffled = data.draw(st.permutations(logs))
    assert replay(shuffled, r, {1: graph}) == stored


@settings(max_examples=300, deadline=None)
@given(logs=event_logs(), graph=dags())
def test_every_score_stays_between_zero_and_the_scale(
    logs: list[MasteryEvent], graph: dict[UUID, set[UUID]]
) -> None:
    r = mastery_config.current()
    scores = replay(logs, r, {1: graph})
    assert all(0 < score <= SCALE for score in scores.values())
