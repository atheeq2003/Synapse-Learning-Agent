"""Mastery score per concept, in fixed-point integers. Pure: no clock, no database.

A score is an integer in `0..SCALE` (parts per million). Every step uses integer arithmetic with
floor division only, so the same events in the same order always give the same scores on every
machine, and a replay is exact.

Each evidence kind maps to a signal (`SIGNAL_OF`). A signal has a weight and the event has a
difficulty multiplier; their product is the step size `g`. A pass moves the score toward `SCALE`
by `g`, a fail moves it toward 0 by `g`. A downstream mistake on a concept lowers the score of
every prerequisite of that concept (the whole prerequisite closure, through the graph) by the
downstream weight. Nothing else changes: a pass does not raise prerequisites here, because a
probe pass writes its own `inferred_pass` row for each prerequisite.

`Rules` carries the weights and the multipliers from `config/mastery.yaml`, already converted to
fixed-point integers by the loader. `Rules.version` is the `config_version` label stored on
every row the rules wrote.
"""

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from synapse.learning.core.knowledge import prerequisite_closure

SCALE: Final = 1_000_000

# Evidence kind -> signal name in config/mastery.yaml. `memory_edit` is absent on purpose: it
# keeps the log complete and never moves a score.
SIGNAL_OF: Final[Mapping[str, str]] = {
    "self_report": "self_report",
    "check_answer": "verification",
    "probe_answer": "probe",
    "inferred_pass": "inferred_pass",
    "chat_signal": "chat_signal",
    "downstream_mistake": "downstream_mistake",
    "review": "review",
    "quick_check": "quick_check",
    "explain_back": "explain_back",
}
SIGNALS: Final = frozenset(SIGNAL_OF.values())
DIFFICULTIES: Final = frozenset({"easy", "medium", "hard"})


@dataclass(frozen=True, slots=True)
class Rules:
    """The fixed-point rules for one `config_version`.

    `weights` has one entry per signal in `SIGNALS`, each 0 to 1; `difficulty` one per name in
    `DIFFICULTIES`, each 0 to 2 (hard is above 1). Both are parts per million.
    """

    version: str
    weights: Mapping[str, int]
    difficulty: Mapping[str, int]

    def __post_init__(self) -> None:
        if set(self.weights) != SIGNALS:
            raise ValueError("weights must name exactly the mastery signals")
        if set(self.difficulty) != DIFFICULTIES:
            raise ValueError("difficulty must name easy, medium and hard")
        if any(not 0 <= value <= SCALE for value in self.weights.values()):
            raise ValueError("weights must be between 0 and 1")
        if any(not 0 <= value <= 2 * SCALE for value in self.difficulty.values()):
            raise ValueError("difficulty multipliers must be between 0 and 2")


@dataclass(frozen=True, slots=True)
class MasteryEvent:
    """One stored event as the rules see it. `graph_version` picks the prerequisite snapshot."""

    seq: int
    concept_id: UUID
    kind: str
    passed: bool
    difficulty: str
    graph_version: int


Prerequisites = Mapping[UUID, Iterable[UUID]]
Scores = Mapping[UUID, int]


def _step_size(rules: Rules, signal: str, difficulty: str) -> int:
    """weight x difficulty, in parts per million, never above SCALE."""
    return min(SCALE, rules.weights[signal] * rules.difficulty[difficulty] // SCALE)


def _raise(score: int, size: int) -> int:
    return score + (SCALE - score) * size // SCALE


def _lower(score: int, size: int) -> int:
    return score - score * size // SCALE


def step(
    scores: Scores,
    event: MasteryEvent,
    rules: Rules,
    graph: Prerequisites,
) -> dict[UUID, int]:
    """The scores that change after one event, as `concept -> new score`.

    Only the concepts that change are returned; an empty dict means the event moved nothing.
    `scores` is not modified. A concept with no entry starts at 0.
    """
    kind = event.kind
    if kind == "downstream_mistake":
        if event.passed:
            raise ValueError("a downstream mistake is never a pass")
        size = _step_size(rules, "downstream_mistake", event.difficulty)
        changed: dict[UUID, int] = {}
        for prerequisite in sorted(prerequisite_closure(event.concept_id, graph), key=str):
            before = scores.get(prerequisite, 0)
            after = _lower(before, size)
            if after != before:
                changed[prerequisite] = after
        return changed

    signal = SIGNAL_OF.get(kind)
    if signal is None:
        return {}
    size = _step_size(rules, signal, event.difficulty)
    if size == 0:
        return {}
    before = scores.get(event.concept_id, 0)
    after = _raise(before, size) if event.passed else _lower(before, size)
    return {} if after == before else {event.concept_id: after}


def replay(
    events: Iterable[MasteryEvent],
    rules: Rules,
    graph_snapshot: Mapping[int, Prerequisites],
) -> dict[UUID, int]:
    """The scores a user's events give, from empty, in `seq` order.

    Each event is applied with the prerequisite snapshot of its own `graph_version`. A version
    with no snapshot raises `KeyError`: a replay never guesses the graph.
    """
    scores: dict[UUID, int] = {}
    for event in sorted(events, key=lambda e: e.seq):
        scores.update(step(scores, event, rules, graph_snapshot[event.graph_version]))
    return {concept: score for concept, score in scores.items() if score}


def graph_fingerprint(edges: Iterable[tuple[UUID, UUID]]) -> int:
    """A graph version that changes exactly when the prerequisite edges change: a positive
    63-bit number from a SHA-256 of the sorted edges. Equal edges always give the same version."""
    text = "\n".join(sorted(f"{source}>{target}" for source, target in edges))
    digest = hashlib.sha256(text.encode("ascii")).digest()
    return (int.from_bytes(digest[:8], "big") & ((1 << 62) - 1)) or 1


def prerequisite_map(edges: Iterable[tuple[UUID, UUID]]) -> dict[UUID, set[UUID]]:
    """Edges as `(prerequisite, concept that needs it)` to `concept -> its direct prerequisites`."""
    needs: dict[UUID, set[UUID]] = {}
    for source, target in edges:
        needs.setdefault(target, set()).add(source)
    return needs
