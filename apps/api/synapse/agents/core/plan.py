"""The planner's proposal, and the checks code runs on it before anything is stored. Pure: no
database, no model, no clock. The caller passes the day count, the learner's map and what is due.

The model answers with one JSON object: days numbered from 1 (day 1 is the day the plan starts),
each with items (a concept id, `learn` or `review`, and the minutes it takes). The checks here
decide whether the plan may be stored:

- the plan has at least one item, its days are 1..n in order, and n is within the days available
  (no later than the deadline);
- at most `MAX_DAYS` days (the shape check in `parse`);
- every concept is on the learner's map, and no concept appears twice;
- each day's minutes stay within the daily time;
- every prerequisite of a planned concept is either already known to the learner or planned on an
  earlier item;
- every review that falls due within the plan is placed on or before its due day, and no review
  is placed for a concept that is not due.

A failed plan is not repaired here: its problems are listed and the specialist sends the model one
more try with them.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_DAYS: Final = 30
GOAL_CHARS: Final = 500  # the stored goal text is cut to this (the column allows 500)
MIN_DAILY_MINUTES: Final = 15
MAX_DAILY_MINUTES: Final = 480
MAX_ITEMS_PER_DAY: Final = 20
# How much of a learner's map the planner's prompt lists. The prompt gives no topic ids, so the map
# tool cannot reach the rest: a plan can only use the concepts listed here.
MAX_CONTEXT_CONCEPTS: Final = 80
# The states a learner already holds: a prerequisite in one of these needs no place in the plan.
HELD_STATES: Final = frozenset({"learned", "fading"})

Kind = Literal["learn", "review"]
ProblemCode = Literal[
    "schema",
    "empty",
    "day_numbers",
    "off_map",
    "duplicate",
    "daily_load",
    "prerequisite_missing",
    "order",
    "review_unknown",
    "review_late",
    "review_missing",
]

# A fixed sentence per code: the model sees these as quoted data, never the learner's words.
PROBLEM_TEXT: Final[dict[ProblemCode, str]] = {
    "schema": "The answer was not one plan object of the expected shape.",
    "empty": "The plan has no items.",
    "day_numbers": "Days must be numbered 1, 2, 3 in order, and no later than the days available.",
    "off_map": "A concept is not on the learner's map.",
    "duplicate": "A concept appears more than once.",
    "daily_load": "A day has more minutes than the daily time.",
    "prerequisite_missing": "A concept needs a prerequisite that is neither known nor planned.",
    "order": "A concept is placed before one of its prerequisites.",
    "review_unknown": "A review is placed for a concept that is not due in these days.",
    "review_late": "A review is placed after its due day.",
    "review_missing": "A review that falls due in these days is not placed.",
}


class PlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    concept_id: UUID
    kind: Kind
    minutes: int = Field(ge=1, le=MAX_DAILY_MINUTES)


class PlanDay(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    day: int = Field(ge=1, le=MAX_DAYS)
    items: list[PlanItem] = Field(max_length=MAX_ITEMS_PER_DAY)


class PlanProposal(BaseModel):
    """The model's one answer. Its shape only; the checks below decide the rest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days: list[PlanDay] = Field(min_length=1, max_length=MAX_DAYS)


@dataclass(frozen=True, slots=True)
class PlanInputs:
    """What the checks compare the plan with, all computed in code by the specialist."""

    horizon: int  # the days available: 1..MAX_DAYS
    daily_minutes: int
    on_map: frozenset[UUID]
    prerequisites: Mapping[UUID, frozenset[UUID]]  # direct prerequisites, among the map's concepts
    held: frozenset[UUID]  # map concepts the learner already holds
    reviews: Mapping[UUID, int]  # concept -> the plan day its review falls due (1..horizon)


@dataclass(frozen=True, slots=True)
class Problem:
    code: ProblemCode
    concept_id: UUID | None = None
    day: int | None = None


def horizon_days(today: date, due_on: date) -> int:
    """The days a plan may cover: today through the deadline, inclusive, at most MAX_DAYS. Zero
    when the deadline is before today."""
    days = (due_on - today).days + 1
    if days < 1:
        return 0
    return min(days, MAX_DAYS)


def review_day(today: date, due: date) -> int:
    """The plan day a review falls due on: day 1 is today, and an overdue review is day 1."""
    return max(1, (due - today).days + 1)


def parse(answer: str) -> PlanProposal | None:
    """The proposal, or None when the answer is not one JSON object of the expected shape."""
    try:
        return PlanProposal.model_validate_json(answer)
    except ValidationError:
        return None


def check(proposal: PlanProposal, inputs: PlanInputs) -> tuple[Problem, ...]:
    """Every problem with the plan, in a stable order. An empty tuple means it may be stored."""
    found: list[Problem] = []
    days = proposal.days
    numbers = [day.day for day in days]
    if numbers != list(range(1, len(days) + 1)) or len(days) > inputs.horizon:
        found.append(Problem("day_numbers"))
    items = [(day.day, index, item) for day in days for index, item in enumerate(day.items)]
    if not items:
        found.append(Problem("empty"))
    seen: set[UUID] = set()
    position: dict[UUID, int] = {}
    for sequence, (day, _, item) in enumerate(items):
        concept = item.concept_id
        if concept not in inputs.on_map:
            found.append(Problem("off_map", concept, day))
            continue
        if concept in seen:
            found.append(Problem("duplicate", concept, day))
            continue
        seen.add(concept)
        position[concept] = sequence
    for plan_day in days:
        if sum(item.minutes for item in plan_day.items) > inputs.daily_minutes:
            found.append(Problem("daily_load", None, plan_day.day))
    for day, _, item in items:
        if item.concept_id not in position:
            continue
        if item.kind == "review":
            due = inputs.reviews.get(item.concept_id)
            if due is None:
                found.append(Problem("review_unknown", item.concept_id, day))
            elif day > due:
                found.append(Problem("review_late", item.concept_id, day))
        if item.kind != "learn":  # a review is of a concept the learner holds: no order to keep
            continue
        for prerequisite in sorted(inputs.prerequisites.get(item.concept_id, ())):
            if prerequisite in inputs.held:
                continue
            if prerequisite not in position:
                found.append(Problem("prerequisite_missing", item.concept_id, day))
            elif position[prerequisite] >= position[item.concept_id]:
                found.append(Problem("order", item.concept_id, day))
    placed_reviews = {
        item.concept_id for _, _, item in items if item.kind == "review" and item.concept_id in seen
    }
    for concept in sorted(inputs.reviews, key=str):
        if concept not in placed_reviews:
            found.append(Problem("review_missing", concept, inputs.reviews[concept]))
    return tuple(found)


def describe(problems: Iterable[Problem]) -> tuple[str, ...]:
    """One line per problem: its fixed sentence, then the concept and day it names, if any."""
    lines: list[str] = []
    for problem in problems:
        parts = [PROBLEM_TEXT[problem.code]]
        if problem.day is not None:
            parts.append(f"Day {problem.day}.")
        if problem.concept_id is not None:
            parts.append(f"Concept {problem.concept_id}.")
        lines.append(" ".join(parts))
    return tuple(lines)


def next_day(days: Iterable[tuple[int, date]], today: date) -> int | None:
    """The plan day to show now: the earliest day dated today or later, or None when the plan has
    no such day. `days` pairs each day number with its date."""
    upcoming = sorted((on, number) for number, on in days if on >= today)
    return upcoming[0][1] if upcoming else None
