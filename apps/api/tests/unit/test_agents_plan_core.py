"""The planner's pure checks: the day arithmetic, the parse, every problem code and the properties
of a plan that passes or fails them."""

import json
from datetime import date
from typing import Any
from uuid import UUID

from hypothesis import assume, given
from hypothesis import strategies as st

from synapse.agents.core import plan as rules

TODAY = date(2026, 12, 15)


def concept(number: int) -> UUID:
    return UUID(int=number)


A, B, C = concept(1), concept(2), concept(3)
CHAIN = {A: frozenset(), B: frozenset({A}), C: frozenset({B})}


def inputs(
    *,
    horizon: int = 3,
    daily: int = 60,
    on_map: frozenset[UUID] = frozenset(CHAIN),
    prerequisites: dict[UUID, frozenset[UUID]] | None = None,
    held: frozenset[UUID] = frozenset(),
    reviews: dict[UUID, int] | None = None,
) -> rules.PlanInputs:
    return rules.PlanInputs(
        horizon=horizon,
        daily_minutes=daily,
        on_map=on_map,
        prerequisites=CHAIN if prerequisites is None else prerequisites,
        held=held,
        reviews=reviews or {},
    )


def item(concept_id: UUID, minutes: int = 20, kind: str = "learn") -> dict[str, object]:
    return {"concept_id": str(concept_id), "kind": kind, "minutes": minutes}


def plan(*days: list[dict[str, object]]) -> rules.PlanProposal:
    numbered = [{"day": number, "items": items} for number, items in enumerate(days, start=1)]
    proposal = rules.parse('{"days": ' + _json(numbered) + "}")
    assert proposal is not None
    return proposal


def _json(value: object) -> str:
    return json.dumps(value)


def codes(problems: tuple[rules.Problem, ...]) -> list[str]:
    return [problem.code for problem in problems]


# --- day arithmetic -----------------------------------------------------------------------------


def test_horizon_counts_today_and_the_deadline_and_stops_at_thirty() -> None:
    assert rules.horizon_days(TODAY, date(2026, 12, 15)) == 1
    assert rules.horizon_days(TODAY, date(2026, 12, 17)) == 3
    assert rules.horizon_days(TODAY, date(2027, 6, 1)) == rules.MAX_DAYS
    assert rules.horizon_days(TODAY, date(2026, 12, 14)) == 0


def test_a_review_falls_on_its_plan_day_and_an_overdue_one_on_day_one() -> None:
    assert rules.review_day(TODAY, date(2026, 12, 15)) == 1
    assert rules.review_day(TODAY, date(2026, 12, 18)) == 4
    assert rules.review_day(TODAY, date(2026, 12, 1)) == 1


def test_parse_accepts_the_shape_and_refuses_anything_else() -> None:
    def one(concept_id: UUID, minutes: int = 5) -> dict[str, object]:
        return {"concept_id": str(concept_id), "kind": "learn", "minutes": minutes}

    assert rules.parse(_json({"days": [{"day": 1, "items": [one(A)]}]})) is not None
    assert rules.parse("not json") is None
    assert rules.parse('{"days": []}') is None  # at least one day
    assert rules.parse(_json({"days": [{"day": 1, "items": [], "state": "learned"}]})) is None
    assert rules.parse(_json({"days": [{"day": 31, "items": []}]})) is None  # at most thirty days
    assert rules.parse(_json({"days": [{"day": 1, "items": [one(A, 0)]}]})) is None


# --- the checks ---------------------------------------------------------------------------------


def test_a_plan_in_order_within_the_time_passes() -> None:
    proposal = plan([item(A)], [item(B)], [item(C)])
    assert rules.check(proposal, inputs()) == ()


def test_a_prerequisite_placed_after_its_dependent_is_an_order_problem() -> None:
    proposal = plan([item(B)], [item(A)])
    problems = rules.check(proposal, inputs(horizon=2))
    assert ("order", B) in [(p.code, p.concept_id) for p in problems]


def test_a_prerequisite_neither_known_nor_planned_is_reported() -> None:
    problems = rules.check(plan([item(B)]), inputs(horizon=1))
    assert codes(problems) == ["prerequisite_missing"]


def test_a_prerequisite_the_learner_holds_needs_no_place() -> None:
    problems = rules.check(plan([item(B)]), inputs(horizon=1, held=frozenset({A})))
    assert problems == ()


def test_a_day_over_the_daily_time_is_reported() -> None:
    proposal = plan([item(A, 40), item(B, 40)])
    assert codes(rules.check(proposal, inputs(horizon=1, daily=60))) == ["daily_load"]


def test_a_concept_off_the_map_is_reported() -> None:
    stray = concept(99)
    problems = rules.check(plan([item(stray)]), inputs(horizon=1, on_map=frozenset(CHAIN)))
    assert [(p.code, p.concept_id) for p in problems] == [("off_map", stray)]


def test_a_concept_placed_twice_is_reported() -> None:
    assert "duplicate" in codes(rules.check(plan([item(A)], [item(A)]), inputs(horizon=2)))


def test_days_must_be_numbered_from_one_and_within_the_horizon() -> None:
    def learn(concept_id: UUID) -> dict[str, object]:
        return {"concept_id": str(concept_id), "kind": "learn", "minutes": 5}

    gap = rules.parse(
        _json({"days": [{"day": 1, "items": [learn(A)]}, {"day": 3, "items": [learn(B)]}]})
    )
    assert gap is not None
    assert codes(rules.check(gap, inputs(horizon=3))) == ["day_numbers"]
    longer = plan([item(A)], [item(B)], [item(C)], [])
    assert codes(rules.check(longer, inputs(horizon=3))) == ["day_numbers"]


def test_a_plan_with_no_items_is_empty() -> None:
    assert codes(rules.check(plan([], []), inputs(horizon=2))) == ["empty"]


def test_a_review_must_be_for_a_due_concept_and_placed_by_its_day() -> None:
    reviews = {A: 1}
    on_time = plan([item(A, kind="review")])
    assert rules.check(on_time, inputs(horizon=1, reviews=reviews, held=frozenset({A}))) == ()
    late = plan([], [item(A, kind="review")])
    assert codes(rules.check(late, inputs(horizon=2, reviews=reviews, held=frozenset({A})))) == [
        "review_late"
    ]
    unknown = plan([item(B, kind="review")])
    assert codes(rules.check(unknown, inputs(horizon=1, reviews=reviews))) == [
        "review_unknown",
        "review_missing",
    ]


def test_a_due_review_left_out_of_the_plan_is_reported() -> None:
    problems = rules.check(plan([item(B)]), inputs(horizon=1, reviews={A: 1}, held=frozenset({A})))
    assert [(p.code, p.concept_id) for p in problems] == [("review_missing", A)]


def test_next_day_is_the_earliest_day_from_today_on() -> None:
    days = [(1, date(2026, 12, 14)), (2, date(2026, 12, 15)), (3, date(2026, 12, 16))]
    assert rules.next_day(days, TODAY) == 2
    assert rules.next_day(days, date(2026, 12, 17)) is None


def test_every_problem_has_a_fixed_sentence() -> None:
    for code in rules.PROBLEM_TEXT:
        assert rules.describe([rules.Problem(code, A, 1)])[0].startswith(rules.PROBLEM_TEXT[code])


# --- properties ---------------------------------------------------------------------------------


@st.composite
def chains_with_a_plan(draw: st.DrawFn) -> tuple[rules.PlanInputs, rules.PlanProposal]:
    """A random map (prerequisites only point to earlier concepts), what the learner holds, what is
    due, and a plan built in order from them: a valid plan by construction."""
    size = draw(st.integers(min_value=1, max_value=8))
    ids = [concept(number + 1) for number in range(size)]
    prerequisites: dict[UUID, frozenset[UUID]] = {}
    for index, node in enumerate(ids):
        earlier = ids[:index]
        chosen = (
            draw(st.lists(st.sampled_from(earlier), unique=True, max_size=3)) if earlier else []
        )
        prerequisites[node] = frozenset(chosen)
    held = frozenset(node for node in ids if draw(st.booleans()))
    reviews = {
        node: draw(st.integers(min_value=1, max_value=6))
        for node in sorted(held, key=str)
        if draw(st.booleans())
    }
    day_of: dict[UUID, int] = {}
    learn_days: dict[int, list[UUID]] = {}
    for node in ids:
        if node in held:
            continue
        needed = [day_of[p] for p in prerequisites[node] if p in day_of]
        day_of[node] = max([0, *needed]) + 1
        learn_days.setdefault(day_of[node], []).append(node)
    last = max([0, *day_of.values(), *reviews.values()])
    assume(last > 0)  # a plan needs at least one day, and one item to be a plan at all
    days: list[list[dict[str, Any]]] = [[] for _ in range(last)]
    for number, nodes in learn_days.items():
        days[number - 1].extend(item(node, 10) for node in nodes)
    for node, number in reviews.items():
        days[number - 1].append(item(node, 10, "review"))
    sums = [sum(int(entry["minutes"]) for entry in day) for day in days]
    check_inputs = rules.PlanInputs(
        horizon=last,
        daily_minutes=max(10, *sums),
        on_map=frozenset(ids),
        prerequisites=prerequisites,
        held=held,
        reviews=reviews,
    )
    return check_inputs, plan(*days)


@given(chains_with_a_plan())
def test_a_plan_built_in_order_always_passes(
    built: tuple[rules.PlanInputs, rules.PlanProposal],
) -> None:
    check_inputs, proposal = built
    assert rules.check(proposal, check_inputs) == ()


@given(chains_with_a_plan(), st.integers(min_value=1, max_value=3))
def test_an_extra_concept_off_the_map_is_always_caught(
    built: tuple[rules.PlanInputs, rules.PlanProposal], extra: int
) -> None:
    check_inputs, proposal = built
    stray = concept(1000 + extra)
    days: list[dict[str, Any]] = [day.model_dump(mode="json") for day in proposal.days]
    days[-1]["items"].append(item(stray))
    changed = rules.parse(_json({"days": days}))
    assert changed is not None
    problems = rules.check(changed, check_inputs)
    assert ("off_map", stray) in [(p.code, p.concept_id) for p in problems]


@given(chains_with_a_plan())
def test_a_due_review_removed_from_the_plan_is_always_caught(
    built: tuple[rules.PlanInputs, rules.PlanProposal],
) -> None:
    check_inputs, proposal = built
    assume(bool(check_inputs.reviews))
    days: list[dict[str, Any]] = [day.model_dump(mode="json") for day in proposal.days]
    for day in days:
        day["items"] = [i for i in day["items"] if i["kind"] != "review"]
    changed = rules.parse(_json({"days": days}))
    assert changed is not None
    assert "review_missing" in codes(rules.check(changed, check_inputs))


@given(chains_with_a_plan())
def test_a_day_pushed_over_the_daily_time_is_always_caught(
    built: tuple[rules.PlanInputs, rules.PlanProposal],
) -> None:
    check_inputs, proposal = built
    days: list[dict[str, Any]] = [day.model_dump(mode="json") for day in proposal.days]
    days[0]["items"].append(item(concept(999), check_inputs.daily_minutes + 1, "review"))
    changed = rules.parse(_json({"days": days}))
    assert changed is not None
    assert "daily_load" in codes(rules.check(changed, check_inputs))


def _take(days: list[dict[str, Any]], concept_id: str) -> dict[str, Any]:
    for day in days:
        for index, entry in enumerate(day["items"]):
            if entry["concept_id"] == concept_id:
                taken: dict[str, Any] = day["items"].pop(index)
                return taken
    raise AssertionError("the concept is not in the plan")


@given(chains_with_a_plan())
def test_a_prerequisite_moved_after_its_dependent_is_always_caught(
    built: tuple[rules.PlanInputs, rules.PlanProposal],
) -> None:
    check_inputs, proposal = built
    days: list[dict[str, Any]] = [day.model_dump(mode="json") for day in proposal.days]
    planned = {entry["concept_id"] for day in days for entry in day["items"]}
    pairs: list[tuple[str, str]] = []
    for day in days:
        for entry in day["items"]:
            if entry["kind"] != "learn":
                continue
            for needed in check_inputs.prerequisites.get(UUID(entry["concept_id"]), ()):
                if needed not in check_inputs.held and str(needed) in planned:
                    pairs.append((entry["concept_id"], str(needed)))
    assume(bool(pairs))
    dependent, prerequisite = pairs[0]
    moved_dependent = _take(days, dependent)
    moved_prerequisite = _take(days, prerequisite)
    days[0]["items"].insert(0, moved_dependent)
    days[-1]["items"].append(moved_prerequisite)
    changed = rules.parse(_json({"days": days}))
    assert changed is not None
    assert "order" in codes(rules.check(changed, check_inputs))


@given(chains_with_a_plan())
def test_a_plan_longer_than_the_days_available_is_always_caught(
    built: tuple[rules.PlanInputs, rules.PlanProposal],
) -> None:
    check_inputs, proposal = built
    days: list[dict[str, Any]] = [day.model_dump(mode="json") for day in proposal.days]
    days.append({"day": len(days) + 1, "items": []})
    changed = rules.parse(_json({"days": days}))
    assert changed is not None
    assert "day_numbers" in codes(rules.check(changed, check_inputs))


@given(st.integers(min_value=31, max_value=45))
def test_a_plan_of_more_than_thirty_days_never_parses(count: int) -> None:
    days = [{"day": number, "items": []} for number in range(1, count + 1)]
    assert rules.parse(_json({"days": days})) is None
