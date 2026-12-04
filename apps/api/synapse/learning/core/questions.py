"""Which questions a learner is asked. Pure: no clock, no randomness, no database.

`pick_questions` serves only `checked` questions, never one from the learner's previous attempt,
only multiple-choice when the model is unavailable (free text cannot be graded without it), and
first one question on each open misconception flag's key point. The seed makes the choice
repeatable: the same bank, history and seed always give the same questions.
"""

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

Level = Literal["recall", "apply", "transfer"]
Kind = Literal["mcq", "free_text"]
Status = Literal["draft", "checked", "rejected"]

LEVELS: Final[tuple[Level, ...]] = ("recall", "apply", "transfer")
# Another fill is wanted when a concept has fewer checked questions than this.
LOW_STOCK: Final = 3
# A concept is not filled again sooner than this after its last fill began (seconds).
FILL_COOLDOWN_SECONDS: Final = 3600
# A queued fill waits this long before the sweeper may fail it (seconds).
FILL_QUEUE_GRACE_SECONDS: Final = 120


@dataclass(frozen=True, slots=True)
class Question:
    """A bank question as the picker sees it: no stem, no key, only what picking needs."""

    id: UUID
    concept_id: UUID
    status: Status
    level: Level
    kind: Kind
    key_point_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class History:
    """What the picker must respect: the last attempt's questions and the open flags' key points."""

    previous_attempt: frozenset[UUID] = frozenset()
    open_key_points: tuple[str, ...] = ()


def needs_fill(checked_count: int, *, low: int = LOW_STOCK) -> bool:
    """True when a concept's stock of checked questions is low."""
    return checked_count < low


def _rank(seed: int, question: Question) -> int:
    """A repeatable pseudo-random order: the same seed ranks the same questions the same way."""
    digest = hashlib.sha256(f"{seed}:{question.id}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def _quotas(level_mix: Mapping[Level, int], count: int) -> list[Level]:
    """The level of each slot: `count` slots shared by weight, largest remainder first."""
    weights = {level: max(0, level_mix.get(level, 0)) for level in LEVELS}
    total = sum(weights.values())
    if total == 0:
        weights = dict.fromkeys(LEVELS, 1)
        total = len(LEVELS)
    exact = {level: weights[level] * count / total for level in LEVELS}
    slots = {level: int(exact[level]) for level in LEVELS}
    by_remainder = sorted(LEVELS, key=lambda lv: (-(exact[lv] - slots[lv]), LEVELS.index(lv)))
    for level in by_remainder[: count - sum(slots.values())]:
        slots[level] += 1
    return [level for level in LEVELS for _ in range(slots[level])]


def pick_questions(
    bank: Sequence[Question],
    history: History,
    level_mix: Mapping[Level, int],
    llm_available: bool,
    seed: int,
    *,
    count: int = 1,
) -> list[Question]:
    """Up to `count` questions: open flags' key points first, then the level mix.

    Fewer than `count` come back when the bank has no more eligible questions; a question from
    the previous attempt is never returned to make up the number.
    """
    eligible = sorted(
        (
            q
            for q in bank
            if q.status == "checked"
            and q.id not in history.previous_attempt
            and (llm_available or q.kind == "mcq")
        ),
        key=lambda q: (_rank(seed, q), str(q.id)),
    )
    picked: list[Question] = []
    left = list(eligible)

    def take(question: Question) -> None:
        picked.append(question)
        left.remove(question)

    for key_point in dict.fromkeys(history.open_key_points):
        if len(picked) >= count:
            return picked
        match = next((q for q in left if key_point in q.key_point_ids), None)
        if match is None:
            continue
        # One question can close several flags: skip a flag a picked question already covers.
        if any(key_point in q.key_point_ids for q in picked):
            continue
        take(match)
    for level in _quotas(level_mix, count - len(picked)):
        match = next((q for q in left if q.level == level), None)
        if match is not None:
            take(match)
    # A level with too few questions leaves slots; the rest of the bank fills them.
    while len(picked) < count and left:
        take(left[0])
    return picked


def checked_count(bank: Collection[Question], concept_id: UUID) -> int:
    return sum(1 for q in bank if q.concept_id == concept_id and q.status == "checked")
