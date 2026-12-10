"""Misconception flags and retraction on real Postgres: a wrong answer tagged sure opens a flag on
the question's key points, a later correct answer closes it, the flag is private to its learner
(RLS), and retracting a question replays the learners who answered it."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from synapse.errors import NotFoundError
from synapse.learning import grading, service
from synapse.learning.retraction import retract
from synapse.platform.db import ContentDatabase, MaintDatabase
from tests.integration import test_grading
from tests.integration.conftest import Stack
from tests.integration.test_grading import Grader, Rig, grade_json

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

# The grading rig and its fixture (the same database and users as the grading tests).
rig = test_grading.rig

T0 = datetime(2031, 6, 1, 12, 0, tzinfo=UTC)


async def open_flags(rig: Rig, user_id: UUID, concept_id: UUID) -> list[tuple[str, str]]:
    """(key point, status) of every flag row the learner has on the concept."""
    rows = await rig.owner(
        "SELECT key_point_id, status FROM misconception_flags"
        " WHERE user_id = :u AND concept_id = :c ORDER BY key_point_id",
        u=user_id,
        c=concept_id,
    )
    return [(row.key_point_id, row.status) for row in rows]


async def flagged_keys(rig: Rig, user_id: UUID, concept_id: UUID) -> dict[UUID, tuple[str, ...]]:
    """The open misconception key points the learner's own reads show on the concept."""
    async with rig.app.user_tx(user_id) as uow:
        return await service.open_misconceptions(uow, [concept_id])


async def test_a_wrong_answer_tagged_sure_opens_a_flag_on_the_key_point(rig: Rig) -> None:
    concept, user = await rig.concept(), await rig.user()
    question = await rig.question(concept)
    async with rig.app.user_tx(user) as uow:
        await grading.submit_mcq(
            uow, question_id=question, selected_index=0, key="sure-wrong-1", now=rig.now, sure=True
        )
    assert await open_flags(rig, user, concept) == [("kp_outer", "open")]
    assert await flagged_keys(rig, user, concept) == {concept: ("kp_outer",)}
    row = (
        await rig.owner("SELECT question_id FROM misconception_flags WHERE user_id = :u", u=user)
    )[0]
    assert row.question_id == question


async def test_a_wrong_answer_not_tagged_sure_opens_nothing(rig: Rig) -> None:
    concept, user = await rig.concept(), await rig.user()
    question = await rig.question(concept)
    async with rig.app.user_tx(user) as uow:
        await grading.submit_mcq(
            uow, question_id=question, selected_index=0, key="unsure-wrong-1", now=rig.now
        )
    assert await open_flags(rig, user, concept) == []
    assert await flagged_keys(rig, user, concept) == {}


async def test_a_later_correct_answer_on_the_key_point_closes_the_flag(rig: Rig) -> None:
    concept, user = await rig.concept(), await rig.user()
    wrong = await rig.question(concept)
    right = await rig.question(concept)
    async with rig.app.user_tx(user) as uow:
        await grading.submit_mcq(
            uow, question_id=wrong, selected_index=0, key="close-1", now=rig.now, sure=True
        )
    async with rig.app.user_tx(user) as uow:
        await grading.submit_mcq(
            uow, question_id=right, selected_index=1, key="close-2", now=rig.now
        )
    assert await open_flags(rig, user, concept) == [("kp_outer", "closed")]
    assert await flagged_keys(rig, user, concept) == {}


async def test_a_sure_tag_on_a_pending_free_text_answer_applies_when_it_is_graded(rig: Rig) -> None:
    concept, user = await rig.concept(), await rig.user()
    question = await rig.question(concept, "free_text")
    # The grader says the outer point is missed and the inner one covered: a wrong answer.
    adapter = Grader(grade_json("missed", "covered"))
    adapter.down = True
    llm = rig.llm(adapter)
    async with rig.app.user_tx(user) as uow:
        pending = await grading.submit_free_text(
            uow,
            llm,
            question_id=question,
            text="A wrong answer, given sure.",
            key="pending-sure-1",
            now=rig.now,
            traceparent=None,
            request_id=None,
            sure=True,
        )
    assert isinstance(pending, grading.GradePending)
    assert await open_flags(rig, user, concept) == []

    adapter.down = False
    rig.now = T0.replace(day=2)
    assert await rig.sweep(llm) == 1
    # Only the point the answer missed is flagged; the covered one is not.
    assert await open_flags(rig, user, concept) == [("kp_outer", "open")]


async def test_another_learner_cannot_read_or_write_the_flags(rig: Rig) -> None:
    concept, owner, other = await rig.concept(), await rig.user(), await rig.user()
    question = await rig.question(concept)
    async with rig.app.user_tx(owner) as uow:
        await grading.submit_mcq(
            uow, question_id=question, selected_index=0, key="rls-1", now=rig.now, sure=True
        )
    assert await open_flags(rig, owner, concept) == [("kp_outer", "open")]

    async with rig.app.user_tx(other) as uow:
        seen = await uow.session.execute(text("SELECT count(*) FROM misconception_flags"))
        assert seen.scalar_one() == 0

    async with rig.app.user_tx(other) as uow:
        with pytest.raises(DBAPIError, match="row-level security"):
            await uow.session.execute(
                text(
                    "INSERT INTO misconception_flags (user_id, concept_id, key_point_id, status,"
                    " updated_seq, updated_at) VALUES (:u, :c, 'kp_x', 'open', 1, now())"
                ),
                {"u": owner, "c": concept},
            )


async def test_retracting_a_question_replays_its_learners_and_rejects_it(
    rig: Rig, stack: Stack
) -> None:
    concept, user = await rig.concept(), await rig.user()
    question = await rig.question(concept)
    async with rig.app.user_tx(user) as uow:
        await grading.submit_mcq(
            uow, question_id=question, selected_index=0, key="retract-1", now=rig.now, sure=True
        )
    assert await open_flags(rig, user, concept) == [("kp_outer", "open")]

    content, maint = ContentDatabase(stack.content_url), MaintDatabase(stack.maint_url)
    try:
        replayed = await retract(content, maint, question, now=rig.now)
        assert replayed == 1
        # The retraction is replayed again: nothing is written twice.
        assert await retract(content, maint, question, now=rig.now) == 1
    finally:
        await content.dispose()
        await maint.dispose()

    status = (await rig.owner("SELECT status FROM questions WHERE id = :q", q=question))[0].status
    assert status == "rejected"
    assert await open_flags(rig, user, concept) == []
    kinds = await rig.owner(
        "SELECT kind, question_id FROM evidence_events WHERE user_id = :u ORDER BY seq", u=user
    )
    assert [(k.kind, k.question_id) for k in kinds] == [
        ("check_answer", question),
        ("question_retracted", question),
    ]


async def test_retracting_a_question_that_is_not_shared_is_not_found(
    rig: Rig, stack: Stack
) -> None:
    content, maint = ContentDatabase(stack.content_url), MaintDatabase(stack.maint_url)
    try:
        with pytest.raises(NotFoundError):
            await retract(content, maint, uuid4(), now=rig.now)
    finally:
        await content.dispose()
        await maint.dispose()


async def test_a_question_nobody_answered_is_rejected_and_replays_no_one(
    rig: Rig, stack: Stack
) -> None:
    concept = await rig.concept()
    await rig.user()
    question = await rig.question(concept)
    content, maint = ContentDatabase(stack.content_url), MaintDatabase(stack.maint_url)
    try:
        assert await retract(content, maint, question, now=rig.now) == 0
    finally:
        await content.dispose()
        await maint.dispose()
    status = (await rig.owner("SELECT status FROM questions WHERE id = :q", q=question))[0].status
    assert status == "rejected"
