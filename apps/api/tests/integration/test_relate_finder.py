"""The relate finder picks a familiar concept for a learner from their own rows only.

Concepts are shared between learners, so the isolation cases seed two learners on the same
concepts and check that each one's anchor and Learned count come from their own evidence.
"""

import asyncio
import random
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from synapse.errors import NotFoundError
from synapse.platform.db import Database
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.tutor.core.relate import Anchor
from synapse.tutor.relate.finder import find_anchor
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_tutor_api import Tutor, open_thread, send, use
from tests.integration.test_tutor_level import edge, know
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


TARGET: tuple[float, ...] = ()  # this test's target direction, a unit vector


def random_unit(dim: int, *, orthogonal_to: tuple[float, ...] = ()) -> list[float]:
    """A random unit vector, made orthogonal to `orthogonal_to` when given."""
    values = [random.gauss(0.0, 1.0) for _ in range(dim)]
    if orthogonal_to:
        dot = sum(v * t for v, t in zip(values, orthogonal_to, strict=True))
        values = [v - dot * t for v, t in zip(values, orthogonal_to, strict=True)]
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values]


@pytest.fixture(autouse=True)
def own_direction(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concepts of other tests share the database. Each test gets a random target direction: in
    this many dimensions a random direction is near-orthogonal to every other concept's, so no
    other concept can outrank the ones this test seeds."""
    monkeypatch.setattr(sys.modules[__name__], "TARGET", tuple(random_unit(EMBEDDING_DIM)))


def vector_at(cosine: float) -> str:
    """A unit vector whose cosine with the target is `cosine`."""
    side = random_unit(EMBEDDING_DIM, orthogonal_to=TARGET)
    values = [
        cosine * t + (1 - cosine * cosine) ** 0.5 * s for t, s in zip(TARGET, side, strict=True)
    ]
    return "[" + ",".join(repr(v) for v in values) + "]"


def concept(api: Api, name: str, cosine: float) -> UUID:
    """A shared concept whose similarity to the target concept is `cosine`."""
    concept_id = uuid4()
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :n, :d, CAST(:v AS vector), now())",
        id=concept_id,
        n=unique(name),
        d=f"About {name}",
        v=vector_at(cosine),
    )
    return concept_id


def target(api: Api) -> UUID:
    return concept(api, "Target", 1.0)


def evidence(api: Api, user: User, concept_id: UUID, kind: str, *, seq: int) -> None:
    api.owner(
        "INSERT INTO evidence_events (id, user_id, seq, concept_id, kind, passed, idempotency_key,"
        " config_version, graph_version, occurred_at, created_at)"
        " VALUES (:id, :u, :seq, :c, :kind, true, :key, 1, 1, now(), now())",
        id=uuid4(),
        u=user.id,
        seq=seq,
        c=concept_id,
        kind=kind,
        key=f"key-{uuid4()}",
    )


def learned(api: Api, user: User, concept_id: UUID, seq: int, kind: str = "check_answer") -> None:
    """Learned (mastery and applied, no card) with one passed event of `kind`."""
    know(api, user, concept_id)
    evidence(api, user, concept_id, kind, seq=seq)


def fading(api: Api, user: User, concept_id: UUID, seq: int) -> None:
    """Learned once, with a review card that is long overdue, so it reads as Fading."""
    api.owner(
        "INSERT INTO knowledge_states (user_id, concept_id, mastery, applied, once_learned,"
        " stability_days, fsrs_difficulty, due_at, last_review, card_started_at,"
        " config_version, updated_seq, updated_at)"
        " VALUES (:u, :c, 900000, true, true, 1.0, 5.0, now() - interval '1 year',"
        " now() - interval '2 years', now() - interval '2 years', '1', 1, now())",
        u=user.id,
        c=concept_id,
    )
    evidence(api, user, concept_id, "check_answer", seq=seq)


def reply_on(api: Api, user: User, concept_id: UUID) -> UUID:
    """A finished tutor reply in the user's thread on the concept; returns the reply's id."""
    use(api, Tutor())
    thread = open_thread(api, user, concept_id)
    response = send(api, user, thread["id"], content="Explain it simply")
    assert response.status_code == 200
    rows = api.owner(
        "SELECT id FROM messages WHERE thread_id = :t AND role = 'assistant'"
        " AND status = 'complete'",
        t=UUID(thread["id"]),
    )
    assert len(rows) == 1
    return UUID(str(rows[0].id))


def fill_up_learned(api: Api, user: User, first_seq: int, count: int = 3) -> None:
    """`count` Learned concepts far from the target (the minimum is 3)."""
    for offset in range(count):
        far = concept(api, f"Far {offset}", 0.05)
        learned(api, user, far, first_seq + offset)


async def _find(url: str, user: User, concept_id: UUID) -> Anchor | None:
    database = Database(url)
    try:
        async with database.user_tx(user.id) as uow:
            return await find_anchor(uow, concept_id, now=NOW)
    finally:
        await database.dispose()


def anchor_for(api: Api, user: User, concept_id: UUID) -> Anchor | None:
    """The finder run as the user, in a fresh loop (seeding above uses its own loop)."""
    return asyncio.run(_find(api.stack.app_url, user, concept_id))


def test_the_learned_neighbour_with_a_reply_is_the_anchor(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near = concept(api, "Near", 0.9)
    edge(api, near, goal)  # a similar_to edge would also do; a prerequisite edge is not used
    api.owner("UPDATE edges SET type = 'similar_to' WHERE src_id = :s", s=near)
    learned(api, user, near, seq=1)
    message = reply_on(api, user, near)
    fill_up_learned(api, user, first_seq=2)

    anchor = anchor_for(api, user, goal)

    assert anchor is not None
    assert (anchor.concept_id, anchor.message_id) == (near, message)
    assert anchor.similarity == pytest.approx(0.9, abs=1e-4)


def test_an_embedding_neighbour_is_a_candidate_without_any_edge(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near = concept(api, "Lookalike", 0.85)
    learned(api, user, near, seq=1)
    reply_on(api, user, near)
    fill_up_learned(api, user, first_seq=2)

    anchor = anchor_for(api, user, goal)
    assert anchor is not None and anchor.concept_id == near


def test_a_candidate_below_the_threshold_gives_no_anchor(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    weak = concept(api, "Weak", 0.5)
    learned(api, user, weak, seq=1)
    reply_on(api, user, weak)
    fill_up_learned(api, user, first_seq=2)
    assert anchor_for(api, user, goal) is None


def test_fewer_than_three_learned_concepts_gives_no_anchor(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    near = concept(api, "Near", 0.95)
    learned(api, user, near, seq=1)
    reply_on(api, user, near)
    learned(api, user, concept(api, "Other", 0.05), seq=2)  # two Learned in all
    assert anchor_for(api, user, goal) is None


def test_a_fading_concept_can_be_the_anchor(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    old = concept(api, "Old", 0.88)
    fading(api, user, old, seq=1)
    reply_on(api, user, old)
    fill_up_learned(api, user, first_seq=2)
    anchor = anchor_for(api, user, goal)
    assert anchor is not None and anchor.concept_id == old


@pytest.mark.parametrize("kind", ["probe_answer", "inferred_pass"])
def test_a_concept_known_only_from_a_probe_or_an_inferred_pass_is_never_kept(
    api: Api, kind: str
) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    inferred = concept(api, "Inferred", 0.95)
    learned(api, user, inferred, seq=1, kind=kind)
    reply_on(api, user, inferred)
    fill_up_learned(api, user, first_seq=2)
    assert anchor_for(api, user, goal) is None


def test_a_concept_without_a_tutor_reply_is_never_kept(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    goal = target(api)
    silent = concept(api, "Silent", 0.95)
    learned(api, user, silent, seq=1)
    fill_up_learned(api, user, first_seq=2)
    assert anchor_for(api, user, goal) is None


def test_another_learner_never_supplies_or_counts_toward_my_anchor(api: Api) -> None:
    mine, theirs = Harness(api).user(confirm=True), Harness(api).user(confirm=True)
    goal = target(api)
    shared_strong = concept(api, "Shared strong", 0.95)
    shared_ok = concept(api, "Shared ok", 0.8)
    for seq, shared in ((1, shared_strong), (2, shared_ok)):
        learned(api, theirs, shared, seq=seq)
        reply_on(api, theirs, shared)
    fill_up_learned(api, theirs, first_seq=3)  # they have five Learned concepts

    learned(api, mine, shared_ok, seq=1)  # I proved it, but I have no reply on it
    fill_up_learned(api, mine, first_seq=2, count=1)  # two Learned in all, mine alone
    assert anchor_for(api, mine, goal) is None

    my_own = concept(api, "My own", 0.78)
    learned(api, mine, my_own, seq=10)
    my_reply = reply_on(api, mine, my_own)
    anchor = anchor_for(api, mine, goal)
    assert anchor is not None
    assert (anchor.concept_id, anchor.message_id) == (my_own, my_reply)


def test_an_unknown_concept_is_not_found_whatever_i_have_learned(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    fill_up_learned(api, user, first_seq=1)
    with pytest.raises(NotFoundError):
        anchor_for(api, user, uuid4())
