"""Relate anchors: which familiar concept a new explanation may build on. Pure: no I/O, no clock.

The finder (`tutor.relate.finder`) gathers candidates and reads each one's state, own-pass and
finished tutor reply; this module decides. A candidate is eligible when the learner Learned or
Faded it, proved it with their own answer, and has a finished tutor reply on it. Among eligible
candidates whose similarity reaches the threshold, the most similar wins (ties by name, then id).
Nothing is returned while the learner has fewer than `min_learned` Learned concepts.

The second half of the module holds the routing rules of the relate planner
(`tutor.relate.graph`): every conditional edge of the graph calls one of these functions.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

RELATE_STATES: Final = frozenset({"learned", "fading"})

# Why a plan ends `plain`. The planner stores the code, never the text of a model answer.
PlainReason = Literal[
    "no_candidates",
    "pick_rejected",
    "judge_rejected",
    "model_unavailable",
    "model_output_invalid",
    "budget_spent",
    "recursion_limit",
]


@dataclass(frozen=True, slots=True)
class Candidate:
    concept_id: UUID
    name: str
    similarity: float  # cosine similarity to the concept about to be explained
    state: str  # the learner's effective state: unknown, learning, learned or fading
    proven: bool  # the learner has a passed check, review or explain-back on it
    message_id: UUID | None  # the earliest finished tutor reply on it in the learner's thread


@dataclass(frozen=True, slots=True)
class Anchor:
    concept_id: UUID
    name: str
    similarity: float
    message_id: UUID  # the tutor reply the learner learned it in


@dataclass(frozen=True, slots=True)
class Rubric:
    """The judge's scores for one bridge, each from 0 to 1."""

    correct: float  # the connection is true
    relevant: float  # the anchor is a fair choice for this concept
    uses_anchor: float  # the bridge actually builds on the anchor


def eligible(candidate: Candidate) -> bool:
    """Learned or Faded, proved by the learner's own answer, with a finished tutor reply."""
    return (
        candidate.state in RELATE_STATES and candidate.proven and candidate.message_id is not None
    )


def offer(
    candidates: Sequence[Candidate],
    *,
    threshold: float,
    min_learned: int,
    learned_count: int,
) -> list[Candidate]:
    """Every eligible candidate that reaches `threshold`, best first. Empty while the learner has
    fewer than `min_learned` Learned concepts."""
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("the similarity threshold is between 0 and 1")
    if learned_count < min_learned:
        return []
    ready = [c for c in candidates if eligible(c) and c.similarity >= threshold]
    return sorted(ready, key=_rank)


def choose(
    candidates: Sequence[Candidate],
    *,
    threshold: float,
    min_learned: int,
    learned_count: int,
) -> Anchor | None:
    """The anchor to build on, or None. None when the learner has fewer than `min_learned`
    Learned concepts, or when no eligible candidate reaches `threshold`."""
    ranked = offer(
        candidates, threshold=threshold, min_learned=min_learned, learned_count=learned_count
    )
    return anchor_of(ranked[0]) if ranked else None


def anchor_of(candidate: Candidate) -> Anchor:
    """The anchor a candidate makes. Only an eligible candidate has the reply it needs."""
    if candidate.message_id is None:
        raise ValueError("a candidate without a tutor reply is not an anchor")
    return Anchor(candidate.concept_id, candidate.name, candidate.similarity, candidate.message_id)


def _rank(candidate: Candidate) -> tuple[float, str, str]:
    """Sort key: most similar first, then name, then id, so the choice never depends on order."""
    return (-candidate.similarity, candidate.name.casefold(), str(candidate.concept_id))


# Routing for the relate planner. Each function returns the next node, or "plain" to end the plan
# with a plain explanation (no further model call).


def may_call_model(*, llm_configured: bool, capacity_available: bool) -> bool:
    """A plan may use a model only when one is set up and the budget and breaker allow a call."""
    return llm_configured and capacity_available


def after_candidates(offered: Sequence[Candidate]) -> Literal["choose", "plain"]:
    return "choose" if offered else "plain"


def picked(chosen: UUID | None, offered: Sequence[UUID]) -> bool:
    """A model's pick counts only when it is one of the ids that were offered to it."""
    return chosen is not None and chosen in offered


def after_choose(accepted: bool) -> Literal["bridge", "plain"]:
    return "bridge" if accepted else "plain"


def after_bridge(drafted: bool) -> Literal["judge", "plain"]:
    return "judge" if drafted else "plain"


def after_judge(judged: bool) -> Literal["decide", "plain"]:
    """A judge that could not be called ends the plan. A judge answer that is unusable is still
    `judged`: it fails in `decide` and the planner may try the next candidate."""
    return "decide" if judged else "plain"


def passes(rubric: Rubric | None, threshold: float) -> bool:
    """Every rubric score reaches the threshold. A missing rubric (an unusable judge answer)
    never passes."""
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("the judge threshold is between 0 and 1")
    if rubric is None:
        return False
    return min(rubric.correct, rubric.relevant, rubric.uses_anchor) >= threshold


def without(pool: Sequence[UUID], failed: UUID) -> list[UUID]:
    """The candidates still to try after `failed` was rejected by the judge."""
    return [candidate for candidate in pool if candidate != failed]


def after_decide(
    *, passed: bool, failures: int, max_retries: int, pool_size: int
) -> Literal["relate", "choose", "plain"]:
    """Use the bridge when it passed. Otherwise try the next candidate, at most `max_retries`
    times (so `max_retries + 1` attempts in all), while candidates are left; else end plain."""
    if passed:
        return "relate"
    if failures <= max_retries and pool_size > 0:
        return "choose"
    return "plain"


# The relate callout of a tutor reply: the plan's link as the reply uses it, and the data block the
# tutor prompt reads. Pure, like the rest of this module.


@dataclass(frozen=True, slots=True)
class Link:
    """A familiar concept a reply builds on: the message it was learned in, and the bridge text."""

    concept_id: UUID
    message_id: UUID
    bridge: str


def link_of(
    *,
    kind: str | None,
    anchor_concept_id: UUID | None,
    source_message_id: UUID | None,
    bridge_text: str | None,
    dismissed: frozenset[UUID],
) -> Link | None:
    """The plan's link, or None: a plain plan, a plan without its parts, or an anchor the learner
    called not helpful for this concept (it is not used again)."""
    if kind != "relate" or anchor_concept_id is None or source_message_id is None:
        return None
    if bridge_text is None or anchor_concept_id in dismissed:
        return None
    return Link(anchor_concept_id, source_message_id, bridge_text)


def prompt_block(anchor_name: str, bridge: str) -> str:
    """The relate data block of the tutor prompt: the familiar concept's name and the draft bridge.
    Both are quoted data; the prompt says what to do with them. Empty for no link."""
    return f"Familiar concept: {anchor_name}\nDraft bridge: {bridge}"
