"""Review cards on real Postgres: a concept that turns Learned stores its card, a review moves the
card and the mastery in the same transaction, a pass on a Fading concept makes it Learned again, and
a replay of the log folds the reviews into the same cards."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from synapse.learning import config as mastery_config
from synapse.learning import repository, service
from synapse.learning.core import book as replay
from synapse.learning.core import knowledge, mastery
from synapse.learning.core.scheduling import Card
from synapse.platform.db import UnitOfWork
from tests.integration.conftest import Stack
from tests.integration.isolation import User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_learning import chain
from tests.integration.test_mastery import run_as, users

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def record_at(stack: Stack, user: User, evidence: service.EvidenceInput, at: datetime) -> None:
    async def go(uow: UnitOfWork) -> service.Recorded:
        return await service.record_evidence(uow, evidence, now=at)

    run_as(stack, user, go)


def apply_pass(stack: Stack, user: User, concept: UUID, key: str, at: datetime) -> None:
    record_at(
        stack,
        user,
        service.CheckAnswer(concept, True, key, at, level="apply"),
        at,
    )


def learn(stack: Stack, user: User, concept: UUID, at: datetime) -> None:
    """Two applied passes, a day apart: with the shipped weight (0.6) the mastery is 0.6, then 0.84,
    so the concept turns Learned on the second pass, at `at + DAY`."""
    for i in range(2):
        apply_pass(stack, user, concept, f"learn-{concept}-{i}", at + i * DAY)


def states(stack: Stack, user: User, concept: UUID, at: datetime) -> str:
    found: dict[UUID, str] = run_as(
        stack, user, lambda uow: service.states_for(uow, [concept], now=at)
    )
    return found[concept]


def stored_card(stack: Stack, user: User, concept: UUID) -> Card | None:
    async def go(uow: UnitOfWork) -> Card | None:
        return (await repository.cards(uow.session, uow.scope.user_id)).get(concept)

    card: Card | None = run_as(stack, user, go)
    return card


def stored_mastery(api: Api, user: User, concept: UUID) -> int:
    return int(
        api.owner(
            "SELECT mastery FROM knowledge_states WHERE user_id = :u AND concept_id = :c",
            u=user.id,
            c=concept,
        )[0][0]
    )


def test_a_concept_that_turns_learned_stores_its_card_at_that_time(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    learn(stack, a, c, T0)
    card = stored_card(stack, a, c)
    assert card is not None
    assert card.started_at == T0 + DAY
    assert card.stability_days > 0
    assert card.due_at >= card.last_review + DAY
    assert card.last_review == card.started_at


def test_a_concept_that_is_not_learned_has_no_card(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    apply_pass(stack, a, c, "once", T0)
    assert stored_card(stack, a, c) is None


def test_a_pass_on_a_faded_concept_makes_it_learned_again(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    learn(stack, a, c, T0)
    due_back = T0 + 60 * DAY
    assert states(stack, a, c, due_back) == "fading"

    record_at(stack, a, service.Review(c, True, "review-pass", due_back, level="apply"), due_back)

    assert states(stack, a, c, due_back) == "learned"
    card = stored_card(stack, a, c)
    assert card is not None
    assert card.last_review == due_back


def test_a_fail_is_a_strong_negative_and_an_fsrs_lapse_in_one_transaction(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    learn(stack, a, c, T0)
    before_mastery = stored_mastery(api, a, c)
    before_card = stored_card(stack, a, c)
    assert before_card is not None
    later = T0 + 10 * DAY

    record_at(stack, a, service.Review(c, False, "review-fail", later, level="apply"), later)

    assert stored_mastery(api, a, c) < before_mastery
    card = stored_card(stack, a, c)
    assert card is not None
    assert card.stability_days < before_card.stability_days
    assert card.due_at == later + DAY


def test_a_repeated_review_key_moves_neither_the_mastery_nor_the_card(
    api: Api, stack: Stack
) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    learn(stack, a, c, T0)
    later = T0 + 10 * DAY
    review = service.Review(c, False, "review-twice", later, level="apply")
    record_at(stack, a, review, later)
    once_card = stored_card(stack, a, c)
    once_mastery = stored_mastery(api, a, c)

    record_at(stack, a, review, later + DAY)

    assert stored_card(stack, a, c) == once_card
    assert stored_mastery(api, a, c) == once_mastery


def test_a_replay_folds_the_reviews_into_the_stored_cards(api: Api, stack: Stack) -> None:
    (a,) = users(api, 1)
    (c,) = chain(api, 1)
    learn(stack, a, c, T0)
    record_at(stack, a, service.Review(c, True, "r1", T0 + 20 * DAY, level="apply"), T0 + 20 * DAY)
    record_at(stack, a, service.Review(c, False, "r2", T0 + 25 * DAY, level="apply"), T0 + 25 * DAY)
    record_at(stack, a, service.Review(c, True, "r3", T0 + 60 * DAY, level="apply"), T0 + 60 * DAY)
    stored = stored_card(stack, a, c)
    assert stored is not None

    async def replayed_card(uow: UnitOfWork) -> Card | None:
        rows = await repository.events(uow.session, uow.scope.user_id)
        snapshots = {}
        for version in {row.graph_version for row in rows}:
            edges = await repository.snapshot(uow.session, version)
            assert edges is not None
            snapshots[version] = mastery.prerequisite_map(edges)
        book, _ = replay.rebuild(
            [service_evidence(row) for row in rows],
            mastery_config.current(),
            snapshots,
            start_of=lambda _c, event: event.recorded_at or T0,
        )
        return book.concepts[c].card

    rebuilt: Card | None = run_as(stack, a, replayed_card)
    assert rebuilt == stored


def service_evidence(row: repository.EventRow) -> knowledge.Evidence:
    return knowledge.Evidence(
        seq=row.seq,
        concept_id=row.concept_id,
        kind=row.kind,
        passed=row.passed,
        difficulty=row.difficulty,
        graph_version=row.graph_version,
        question_id=row.question_id,
        level=row.level,
        sure=row.sure,
        key_point_ids=row.key_point_ids,
        recorded_at=row.recorded_at,
    )
