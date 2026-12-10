"""The old Known rule, kept so a rescore can count what is no longer Learned."""

from uuid import UUID

from synapse.learning.core import legacy
from synapse.learning.core.knowledge import Evidence

BASE, MID, TOP = UUID(int=1), UUID(int=2), UUID(int=3)
SNAPSHOTS = {legacy.GRAPH_VERSION: {TOP: {MID}, MID: {BASE}}}


def event(seq: int, concept: UUID, kind: str = "check_answer", passed: bool = True) -> Evidence:
    return Evidence(seq=seq, concept_id=concept, kind=kind, passed=passed)


def test_a_pass_makes_the_concept_and_all_its_prerequisites_known() -> None:
    for kind in ("check_answer", "probe_answer", "inferred_pass"):
        assert legacy.known([event(1, TOP, kind)], SNAPSHOTS) == {BASE, MID, TOP}


def test_a_fail_a_chat_signal_and_a_positive_self_report_add_nothing() -> None:
    events = [
        event(1, TOP, passed=False),
        event(2, MID, "chat_signal"),
        event(3, BASE, "self_report"),
        event(4, BASE, "memory_edit", passed=False),
    ]
    assert legacy.known(events, SNAPSHOTS) == frozenset()


def test_i_dont_know_removes_its_own_concept_until_a_later_pass() -> None:
    events = [event(1, TOP), event(2, MID, "self_report", passed=False)]
    assert legacy.known(events, SNAPSHOTS) == {BASE, TOP}
    assert legacy.known([*events, event(3, TOP)], SNAPSHOTS) == {BASE, MID, TOP}


def test_events_apply_in_seq_order() -> None:
    events = [event(2, BASE, "self_report", passed=False), event(1, BASE)]
    assert legacy.known(events, SNAPSHOTS) == frozenset()
