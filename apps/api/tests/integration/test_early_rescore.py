"""A rescore of evidence from before mastery scores, on real Postgres: the old log is replayed
under the current rules, review cards start at the time of the rescore, and the concepts that
were Known and are not Learned any more are counted."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from synapse.graph.core import personal_map
from synapse.learning import config as mastery_config
from synapse.learning import rescore, retraction, service
from synapse.learning.core.mastery import Rules
from synapse.learning.service import CheckAnswer
from synapse.platform.db import ContentDatabase, MaintDatabase
from tests.integration.conftest import Stack
from tests.integration.isolation import MADE_CONCEPTS, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_learning import chain
from tests.integration.test_mastery import record, run_as, users

pytestmark = pytest.mark.integration

# The old events happened weeks before the rescore.
THEN = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture(autouse=True)
def no_early_snapshot(api: Api) -> None:
    """The snapshot of the early graph version is stored once per database; each test here makes
    its own edges, so it starts without one."""
    api.owner("DELETE FROM graph_snapshots WHERE graph_version = 1")


def concepts_in_a_chain(api: Api, length: int) -> list[UUID]:
    """`chain`, with the concepts removed again when the test ends."""
    ids = chain(api, length)
    MADE_CONCEPTS.extend(ids)
    return ids


def question(api: Api, concept: UUID, level: str) -> UUID:
    question_id = uuid4()
    api.owner(
        "INSERT INTO questions (id, concept_id, status, level, kind, stem, options, answer_index,"
        " rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, 'checked', :level, 'mcq', 'A question?', '[\"a\",\"b\"]', 1, '[]',"
        " ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
        id=question_id,
        c=concept,
        level=level,
    )
    return question_id


class EarlyLog:
    """Writes a learner's log the way the first releases stored it: config "0", graph version 1,
    no level on the event, and the answered question only on the stored answer."""

    def __init__(self, api: Api, user: User) -> None:
        self.api = api
        self.user = user
        self.seq = 0

    def event(self, concept: UUID, kind: str, *, passed: bool = True) -> int:
        self.seq += 1
        self.api.owner(
            "INSERT INTO evidence_events (id, user_id, seq, concept_id, kind, passed,"
            " idempotency_key, config_version, graph_version, occurred_at, created_at)"
            " VALUES (:id, :u, :seq, :c, :kind, :passed, :key, '0', 1, :at, :at)",
            id=uuid4(),
            u=self.user.id,
            seq=self.seq,
            c=concept,
            kind=kind,
            passed=passed,
            key=uuid4().hex,
            at=THEN,
        )
        return self.seq

    def answer(self, concept: UUID, level: str, kind: str = "check_answer") -> UUID:
        """A passed answer to a question of this level. Returns the question."""
        seq = self.event(concept, kind)
        question_id = question(self.api, concept, level)
        self.api.owner(
            "INSERT INTO check_answers (id, user_id, question_id, concept_id, kind,"
            " selected_index, passed, evidence_seq, idempotency_key, created_at)"
            " VALUES (:id, :u, :q, :c, 'mcq', 1, true, :seq, :key, :at)",
            id=uuid4(),
            u=self.user.id,
            q=question_id,
            c=concept,
            seq=seq,
            key=uuid4().hex,
            at=THEN,
        )
        return question_id


def run_rescore(stack: Stack, rules: Rules, concepts: list[UUID], now: datetime) -> rescore.Outcome:
    async def go() -> rescore.Outcome:
        maint = MaintDatabase(stack.maint_url)
        try:
            return await rescore.request_and_run(
                maint, rules=rules, concept_ids=frozenset(concepts), now=now
            )
        finally:
            await maint.dispose()

    return asyncio.run(go())


def new_rules(label: str) -> Rules:
    return replace(mastery_config.current(), version=f"{label}-{uuid4().hex[:6]}")


def states(stack: Stack, user: User, concepts: list[UUID]) -> dict[UUID, str]:
    found: dict[UUID, str] = run_as(
        stack, user, lambda uow: service.states_for(uow, concepts, now=NOW)
    )
    return found


def cards(api: Api, user: User) -> dict[UUID, tuple[datetime, datetime]]:
    """concept -> (last review, due)."""
    rows = api.owner(
        "SELECT concept_id, last_review, due_at FROM knowledge_states"
        " WHERE user_id = :u AND due_at IS NOT NULL",
        u=user.id,
    )
    return {row[0]: (row[1], row[2]) for row in rows}


def test_an_early_log_is_rescored_and_reviews_start_at_rescore_time(api: Api, stack: Stack) -> None:
    a, b = users(api)
    base, mid = concepts_in_a_chain(api, 2)  # mid needs base
    (applied,) = concepts_in_a_chain(api, 1)
    (recalled,) = concepts_in_a_chain(api, 1)
    (forgotten,) = concepts_in_a_chain(api, 1)
    concepts = [base, mid, applied, recalled, forgotten]

    log = EarlyLog(api, a)
    log.answer(mid, "apply", "probe_answer")  # one pass: not enough mastery
    log.event(base, "inferred_pass")
    log.answer(applied, "apply", "probe_answer")  # two passes, one of them applied
    log.answer(applied, "transfer")
    log.answer(recalled, "recall")  # enough mastery, but never applied
    log.answer(recalled, "recall")
    log.answer(forgotten, "apply")
    log.answer(forgotten, "apply")
    log.event(forgotten, "self_report", passed=False)  # "I don't know this"
    other = EarlyLog(api, b)
    other.answer(applied, "apply")
    other.answer(applied, "apply")

    rules = new_rules("early")
    outcome = run_rescore(stack, rules, concepts, NOW)

    assert (outcome.status, outcome.users_done) == ("done", 2)
    assert states(stack, a, concepts) == {
        base: "learning",
        mid: "learning",
        applied: "learned",
        recalled: "learning",
        forgotten: "unknown",
    }
    assert states(stack, b, [applied]) == {applied: "learned"}
    # base, mid and recalled were Known and are not Learned. "forgotten" was not Known.
    assert outcome.known_not_learned == 3
    row = api.owner(
        "SELECT status, users_done, known_not_learned FROM rescores WHERE config_version = :v",
        v=rules.version,
    )[0]
    assert tuple(row) == ("done", 2, 3)

    for user in (a, b):
        held = cards(api, user)
        # A card is made when a concept turns Learned in the replay, and kept after that.
        turned_learned = {
            row[0]
            for row in api.owner(
                "SELECT concept_id FROM knowledge_states WHERE user_id = :u AND once_learned",
                u=user.id,
            )
        }
        assert set(held) == turned_learned
        assert applied in held
        last_review, due = held[applied]
        assert last_review == NOW
        assert due >= NOW + timedelta(days=1)
        labels = api.owner(
            "SELECT DISTINCT config_version FROM knowledge_states WHERE user_id = :u", u=user.id
        )
        assert [r[0] for r in labels] == [rules.version]
    # The log itself is as it was.
    kept = api.owner(
        "SELECT DISTINCT config_version, level FROM evidence_events WHERE user_id = :u", u=a.id
    )
    assert [tuple(r) for r in kept] == [("0", None)]

    # What is not Learned is back on the learner's path; what is Learned is not.
    nodes = [personal_map.BaseNode(c, 1, i) for i, c in enumerate([base, mid, applied, recalled])]
    root = uuid4()
    view = personal_map.personal_map(
        personal_map.BaseMap(root, [personal_map.BaseNode(root, 0, 9), *nodes], [(base, mid)]),
        personal_map.PrivateExtensions(),
        states(stack, a, [base, mid, applied, recalled]),  # type: ignore[arg-type]
        personal_map.Calibration(shown_depth=3),
        NOW,
    )
    assert set(view.path) == {base, mid, recalled}


def test_a_later_replay_gives_the_same_count_and_keeps_the_card(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (strong,) = concepts_in_a_chain(api, 1)
    (weak,) = concepts_in_a_chain(api, 1)
    log = EarlyLog(api, a)
    log.answer(strong, "apply")
    log.answer(strong, "apply")
    log.answer(weak, "apply")

    first = new_rules("first")
    assert run_rescore(stack, first, [strong, weak], NOW).known_not_learned == 1
    held = cards(api, a)
    assert set(held) == {strong}

    # The same version and scope again does nothing and still reports the count.
    again = run_rescore(stack, first, [strong, weak], NOW + timedelta(days=1))
    assert (again.status, again.known_not_learned) == ("skipped", 1)

    later = run_rescore(stack, new_rules("second"), [strong, weak], NOW + timedelta(days=5))
    assert (later.status, later.known_not_learned) == ("done", 1)
    assert cards(api, a) == held

    # An answer after the rescore leaves the card in place.
    record(stack, a, CheckAnswer(strong, True, "after", NOW))
    assert cards(api, a) == held


def test_the_early_graph_is_stored_once_so_a_new_edge_changes_no_replay(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    base, top = concepts_in_a_chain(api, 2)
    (extra,) = concepts_in_a_chain(api, 1)
    EarlyLog(api, a).answer(top, "apply")
    assert run_rescore(stack, new_rules("before"), [top], NOW).known_not_learned == 2

    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=extra,
        d=base,
    )
    assert run_rescore(stack, new_rules("after"), [top], NOW).known_not_learned == 2
    assert api.owner("SELECT count(*) FROM graph_snapshots WHERE graph_version = 1")[0][0] == 1


def test_an_early_answer_to_a_question_rejected_since_adds_nothing(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (concept,) = concepts_in_a_chain(api, 1)
    log = EarlyLog(api, a)
    log.answer(concept, "apply")
    log.answer(concept, "apply")
    api.owner("UPDATE questions SET status = 'rejected' WHERE concept_id = :c", c=concept)

    outcome = run_rescore(stack, new_rules("rejected"), [concept], NOW)

    assert states(stack, a, [concept]) == {concept: "unknown"}
    assert cards(api, a) == {}
    # The old rule had it as Known, so it is counted.
    assert outcome.known_not_learned == 1


def test_retracting_an_early_question_reaches_its_learner_and_keeps_the_other_cards(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    (kept,) = concepts_in_a_chain(api, 1)
    (hit,) = concepts_in_a_chain(api, 1)
    log = EarlyLog(api, a)
    log.answer(kept, "apply")
    log.answer(kept, "apply")
    wrong = log.answer(hit, "apply")
    log.answer(hit, "apply")
    run_rescore(stack, new_rules("retract"), [kept, hit], NOW)
    held = cards(api, a)
    assert set(held) == {kept, hit}

    async def go() -> int:
        content, maint = ContentDatabase(stack.content_url), MaintDatabase(stack.maint_url)
        try:
            return await retraction.retract(content, maint, wrong, now=NOW + timedelta(days=1))
        finally:
            await content.dispose()
            await maint.dispose()

    assert asyncio.run(go()) == 1
    assert states(stack, a, [kept, hit]) == {kept: "learned", hit: "learning"}
    # `hit` has one pass left, so it was never Learned in this replay and loses its card.
    assert cards(api, a) == {kept: held[kept]}


def test_only_early_evidence_is_counted_as_known_before(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (old,) = concepts_in_a_chain(api, 1)
    (new,) = concepts_in_a_chain(api, 1)
    EarlyLog(api, a).answer(old, "apply")
    record(stack, a, CheckAnswer(new, True, "since", NOW))

    outcome = run_rescore(stack, new_rules("mixed"), [old, new], NOW)

    assert (outcome.status, outcome.known_not_learned) == ("done", 1)


def test_a_concept_merged_since_is_counted_once_and_by_its_surviving_id(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    (survivor,) = concepts_in_a_chain(api, 1)
    (merged,) = concepts_in_a_chain(api, 1)
    (strong,) = concepts_in_a_chain(api, 1)
    (merged_into_strong,) = concepts_in_a_chain(api, 1)
    log = EarlyLog(api, a)
    log.answer(survivor, "apply")  # both ids of one weak concept
    log.answer(merged, "apply")
    log.answer(strong, "apply")
    log.answer(strong, "apply")
    log.answer(merged_into_strong, "apply")  # weak by itself, but it reads as `strong` now
    for old_id, new_id in ((merged, survivor), (merged_into_strong, strong)):
        api.owner(
            "INSERT INTO concept_aliases (old_id, new_id, alias_name, created_at)"
            " VALUES (:o, :n, :name, now())",
            o=old_id,
            n=new_id,
            name=f"merged-{old_id.hex}",
        )

    try:
        outcome = run_rescore(
            stack, new_rules("merged"), [survivor, merged, strong, merged_into_strong], NOW
        )
    finally:
        api.owner(
            "DELETE FROM concept_aliases WHERE old_id IN (:a, :b)", a=merged, b=merged_into_strong
        )

    assert (outcome.status, outcome.known_not_learned) == ("done", 1)


def test_early_history_does_not_let_a_later_graph_be_guessed(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    base, top = concepts_in_a_chain(api, 2)
    EarlyLog(api, a).answer(base, "apply")
    record(stack, a, CheckAnswer(top, True, "since", NOW))
    api.owner(
        "DELETE FROM graph_snapshots WHERE graph_version IN"
        " (SELECT graph_version FROM evidence_events WHERE user_id = :u)",
        u=a.id,
    )

    outcome = run_rescore(stack, new_rules("guess"), [base, top], NOW)

    assert (outcome.status, outcome.error_code) == ("failed", "graph_snapshot_missing")
