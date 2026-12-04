"""The checked question bank on real Postgres with the fixture LLM: fill, check, reject,
job idempotency, the after-commit hook, low-stock refills, and who may read or write the rows."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from synapse.learning import fills, service
from synapse.learning.core.questions import FILL_COOLDOWN_SECONDS, LOW_STOCK, History
from synapse.learning.questionfill import (
    CheckFailedError,
    QuestionFiller,
    after_map_commit,
    create_fills_for_map,
    sweep_expired_fills,
)
from synapse.platform.db import ContentDatabase, Database, SchedDatabase
from synapse.platform.llm.adapters.base import Completion, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.errors import LlmProviderError
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.integration.conftest import Stack
from tests.integration.test_map_stream import vector
from tests.llm import FakeRecorder, gateway

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

T0 = datetime(2031, 6, 1, 12, 0, tzinfo=UTC)
WRONG_KEY = "WRONG KEY"
STEM = '<data name="stem">\n(.*?)\n</data>'


def mcq(stem: str, *, level: str = "recall", kp: str = "kp_main") -> dict[str, Any]:
    return {
        "level": level,
        "kind": "mcq",
        "stem": stem,
        "options": ["a", "b", "c"],
        "answer_index": 1,
        "rubric": [],
        "key_point_ids": [kp],
    }


def free(stem: str, kp: str = "kp_free") -> dict[str, Any]:
    return {
        "level": "transfer",
        "kind": "free_text",
        "stem": stem,
        "options": [],
        "answer_index": None,
        "rubric": [{"key_point_id": kp, "text": "Says why."}],
        "key_point_ids": [kp],
    }


GOOD_SET = [
    mcq("m1"),
    mcq("m2", level="apply"),
    mcq(f"m3 {WRONG_KEY}", level="apply", kp="kp_other"),
    mcq("m4", level="transfer"),
    free("f1"),
    free("f2"),
]


class Scripted(FixtureAdapter):
    """Writes the questions it is told to and checks keys: a stem holding WRONG KEY fails."""

    def __init__(self, generated: str | None = None) -> None:
        super().__init__({"concept_match@v1": json.dumps({"same_idea": False})})
        self.generated = generated if generated is not None else json.dumps({"questions": GOOD_SET})
        self.generate_calls = 0
        self.check_calls = 0
        self.fail = False
        self.fail_check = False

    async def complete(self, request: LlmRequest) -> Completion:
        if request.prompt_id == "question_generate@v1":
            self.generate_calls += 1
            if self.fail:
                raise LlmProviderError("down")
            return Completion(text=self.generated, usage=self._usage(request, self.generated))
        if request.prompt_id == "question_check@v1":
            self.check_calls += 1
            if self.fail_check:
                raise LlmProviderError("down")
            body = request.messages[-1].content
            ok = WRONG_KEY not in body
            answer = json.dumps({"key_correct": ok, "only_one_correct": True})
            return Completion(text=answer, usage=self._usage(request, answer))
        return await super().complete(request)


class RaisingGateway:
    """Stands in for the gateway where the model answer is replaced by an error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        raise self.error


@dataclass
class Rig:
    stack: Stack
    app: Database
    content: ContentDatabase
    sched: SchedDatabase
    clock_now: datetime = T0
    concepts: list[UUID] = field(default_factory=list)

    def clock(self) -> datetime:
        return self.clock_now

    def filler(
        self, adapter: FixtureAdapter, *, transient: tuple[type[Exception], ...] = ()
    ) -> QuestionFiller:
        llm = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
        return QuestionFiller(
            content_db=self.content, gateway=llm, clock=self.clock, transient=transient
        )

    def filler_with(
        self, llm: Any, *, transient: tuple[type[Exception], ...] = ()
    ) -> QuestionFiller:
        return QuestionFiller(
            content_db=self.content, gateway=llm, clock=self.clock, transient=transient
        )

    async def lease_token(self, fill_id: UUID) -> UUID | None:
        rows = await self.owner("SELECT lease_token FROM question_fills WHERE id = :i", i=fill_id)
        return rows[0].lease_token  # type: ignore[no-any-return]

    async def owner(self, sql: str, **params: Any) -> list[Any]:
        engine = create_async_engine(self.stack.migrate_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(sql), params)
                return list(result.fetchall()) if result.returns_rows else []
        finally:
            await engine.dispose()

    async def concept(self, name: str = "Concept") -> UUID:
        concept_id = uuid4()
        await self.owner(
            "INSERT INTO concepts (id, name, description, embedding, created_at)"
            " VALUES (:id, :n, :d, CAST(:v AS vector), now())",
            id=concept_id,
            n=f"{name} {concept_id.hex[:8]}",
            d="A thing to learn",
            v=vector(),
        )
        self.concepts.append(concept_id)
        return concept_id

    async def user(self) -> UUID:
        user_id = uuid4()
        await self.owner(
            "INSERT INTO users (id, email, password_hash) VALUES (:id, :e, 'x')",
            id=user_id,
            e=f"{user_id.hex}@example.test",
        )
        return user_id

    async def fill_row(self, concept_id: UUID) -> UUID:
        """A running fill row, made the way the hook makes one."""
        fill_id = uuid4()
        async with self.content.content_tx() as uow:
            written = await fills.insert_fill(
                uow.session,
                fill_id=fill_id,
                concept_id=concept_id,
                lease_until=self.clock_now + timedelta(minutes=2),
                traceparent=None,
                request_id=None,
                now=self.clock_now,
                every_fill=False,
                cutoff=self.clock_now,
            )
        assert written
        return fill_id

    async def questions(self, concept_id: UUID) -> list[Any]:
        return await self.owner(
            "SELECT status, kind, stem, owner_user_id, check_prompt_id, prompt_id, model"
            " FROM questions WHERE concept_id = :c ORDER BY stem",
            c=concept_id,
        )

    async def fill_status(self, fill_id: UUID) -> tuple[str, str | None]:
        row = (
            await self.owner(
                "SELECT status, error_code FROM question_fills WHERE id = :i", i=fill_id
            )
        )[0]
        return row.status, row.error_code

    async def stock(self, concept_id: UUID, count: int) -> None:
        """`count` checked shared questions, as the owner."""
        for n in range(count):
            await self.owner(
                "INSERT INTO questions (id, concept_id, status, level, kind, stem, options,"
                " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
                " VALUES (:id, :c, 'checked', 'recall', 'mcq', :s, '[\"a\",\"b\"]', 0, '[]',"
                " ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
                id=uuid4(),
                c=concept_id,
                s=f"stock {n}",
            )

    async def serve(self, user_id: UUID, concept_id: UUID, **history: Any) -> service.Served:
        async with self.app.user_tx(user_id) as uow:
            return await service.serve_questions(
                uow,
                concept_id=concept_id,
                history=History(**history),
                level_mix={"recall": 1, "apply": 1, "transfer": 1},
                llm_available=True,
                seed=1,
                count=3,
                now=self.clock_now,
                traceparent=None,
                request_id=None,
            )


@pytest.fixture
async def rig(stack: Stack) -> AsyncIterator[Rig]:
    the_rig = Rig(
        stack,
        Database(stack.app_url),
        ContentDatabase(stack.content_url),
        SchedDatabase(stack.sched_url),
    )
    yield the_rig
    ids = the_rig.concepts
    if ids:
        await the_rig.owner("DELETE FROM questions WHERE concept_id = ANY(:ids)", ids=ids)
        await the_rig.owner("DELETE FROM question_fills WHERE concept_id = ANY(:ids)", ids=ids)
        await the_rig.owner("DELETE FROM base_map_nodes WHERE concept_id = ANY(:ids)", ids=ids)
        await the_rig.owner("DELETE FROM base_maps WHERE root_concept_id = ANY(:ids)", ids=ids)
        await the_rig.owner("DELETE FROM concepts WHERE id = ANY(:ids)", ids=ids)
    for db in (the_rig.app, the_rig.content, the_rig.sched):
        await db.dispose()


async def test_a_fill_generates_checks_and_rejects_the_bad_key(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    adapter = Scripted()

    assert await rig.filler(adapter).run(fill_id) == "done"

    rows = await rig.questions(concept)
    by_stem = {r.stem: r for r in rows}
    assert len(rows) == 6
    assert by_stem[f"m3 {WRONG_KEY}"].status == "rejected"
    assert [r.status for r in rows if WRONG_KEY not in r.stem] == ["checked"] * 5
    assert all(r.owner_user_id is None for r in rows)  # shared
    assert all((r.prompt_id, r.model) == ("question_generate@v1", "fixture") for r in rows)
    # Each MCQ key was checked by the check prompt; free text has no key to check.
    assert {r.check_prompt_id for r in rows if r.kind == "mcq"} == {"question_check@v1"}
    assert {r.check_prompt_id for r in rows if r.kind == "free_text"} == {None}
    assert (adapter.generate_calls, adapter.check_calls) == (1, 4)
    assert await rig.fill_status(fill_id) == ("done", None)


async def test_only_checked_questions_reach_the_bank_and_a_learner(rig: Rig) -> None:
    concept = await rig.concept()
    await rig.filler(Scripted()).run(await rig.fill_row(concept))
    user_id = await rig.user()

    async with rig.app.user_tx(user_id) as uow:
        bank = await fills.bank(uow.session, concept)
    assert len(bank) == 5
    assert {q.status for q in bank} == {"checked"}

    served = await rig.serve(user_id, concept)
    assert len(served.questions) == 3
    assert all(WRONG_KEY not in q.stem for q in served.questions)
    assert served.fill_id is None  # five checked questions is enough stock


async def test_a_fill_that_runs_twice_stores_and_checks_nothing_again(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    adapter = Scripted()
    filler = rig.filler(adapter)

    assert await filler.run(fill_id) == "done"
    assert await filler.run(fill_id) == "skipped"  # a redelivered message

    assert len(await rig.questions(concept)) == 6
    assert (adapter.generate_calls, adapter.check_calls) == (1, 4)


async def test_invalid_model_output_fails_the_fill_and_stores_nothing(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    bad = json.dumps({"questions": [mcq("only two options") | {"options": ["a", "b"]}]})

    assert await rig.filler(Scripted(bad)).run(fill_id) == "failed"

    assert await rig.questions(concept) == []
    assert await rig.fill_status(fill_id) == ("failed", "generation_failed")


async def test_a_provider_error_fails_the_fill_and_a_later_fill_can_run(rig: Rig) -> None:
    concept = await rig.concept()
    first = await rig.fill_row(concept)
    down = Scripted()
    down.fail = True
    assert await rig.filler(down).run(first) == "failed"

    rig.clock_now += timedelta(seconds=FILL_COOLDOWN_SECONDS + 1)
    second = await rig.fill_row(concept)
    assert await rig.filler(Scripted()).run(second) == "done"
    assert len(await rig.questions(concept)) == 6


async def test_a_later_fill_is_told_the_key_points_of_questions_that_were_not_rejected(
    rig: Rig,
) -> None:
    concept = await rig.concept()
    await rig.filler(Scripted()).run(await rig.fill_row(concept))
    async with rig.content.content_tx() as uow:
        assert await fills.existing_key_points(uow.session, concept) == [
            "kp_free",
            "kp_main",
        ]  # kp_other only had the rejected question


async def test_the_after_commit_hook_makes_one_fill_per_new_concept(rig: Rig) -> None:
    root, a, b = [await rig.concept(n) for n in ("Root", "Alpha", "Beta")]
    map_id = uuid4()
    await rig.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=root,
    )
    for position, concept in enumerate((root, a, b)):
        await rig.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :p)",
            m=map_id,
            c=concept,
            d=position,
            p=position,
        )
    await rig.stock(b, 1)  # Beta already has a question, so it is not new

    @dataclass(frozen=True)
    class Committed:
        build_id: UUID
        base_map_id: UUID

    sent: list[UUID] = []

    async def dispatch(fill_id: UUID, traceparent: str | None, request_id: str | None) -> None:
        sent.append(fill_id)

    hook = after_map_commit(rig.content, rig.clock, dispatch)
    committed = Committed(uuid4(), map_id)
    await hook(committed)
    await hook(committed)  # the same map again: nothing new

    rows = await rig.owner(
        "SELECT concept_id, status FROM question_fills WHERE concept_id = ANY(:ids)",
        ids=[root, a, b],
    )
    assert sorted(r.concept_id for r in rows) == sorted([root, a])
    assert {r.status for r in rows} == {"running"}
    assert len(sent) == 2
    again = await create_fills_for_map(
        rig.content,
        committed,
        now=rig.clock(),
        traceparent=None,
        request_id=None,
    )
    assert again == []


async def test_low_stock_enqueues_one_fill_until_the_cooldown_passes(rig: Rig) -> None:
    concept = await rig.concept()
    user_id = await rig.user()
    await rig.stock(concept, LOW_STOCK - 1)

    first = await rig.serve(user_id, concept)
    assert first.fill_id is not None
    second = await rig.serve(user_id, concept)
    assert second.fill_id is None  # one is already running

    await rig.filler(Scripted(json.dumps({"questions": [free("f")]}))).run(first.fill_id)
    assert (await rig.serve(user_id, concept)).fill_id is None  # done, but within the cooldown

    rig.clock_now += timedelta(seconds=FILL_COOLDOWN_SECONDS + 1)
    later = await rig.serve(user_id, concept)  # LOW_STOCK - 1 + 1 checked: no longer low
    assert later.fill_id is None
    other = await rig.concept()
    await rig.stock(other, 1)
    assert (await rig.serve(user_id, other)).fill_id is not None


async def test_enough_stock_enqueues_nothing(rig: Rig) -> None:
    concept = await rig.concept()
    await rig.stock(concept, LOW_STOCK)
    served = await rig.serve(await rig.user(), concept)
    assert served.fill_id is None
    assert await rig.owner("SELECT 1 FROM question_fills WHERE concept_id = :c", c=concept) == []


async def test_an_expired_fill_is_failed_by_the_sweeper(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    now = rig.clock_now + timedelta(hours=1)

    failed = await sweep_expired_fills(sched_db=rig.sched, content_db=rig.content, now=now)

    assert failed >= 1
    assert await rig.fill_status(fill_id) == ("failed", "lease_expired")


async def test_the_app_role_reads_shared_rows_and_own_rows_but_writes_none(rig: Rig) -> None:
    concept = await rig.concept()
    await rig.stock(concept, 1)
    alice, bob = await rig.user(), await rig.user()
    await rig.owner(
        "INSERT INTO questions (id, concept_id, owner_user_id, status, level, kind, stem, options,"
        " answer_index, rubric, key_point_ids, prompt_id, model, created_at, checked_at)"
        " VALUES (:id, :c, :u, 'checked', 'recall', 'mcq', 'alice only', '[\"a\",\"b\"]', 0, '[]',"
        " ARRAY['kp_main'], 'question_generate@v1', 'fixture', now(), now())",
        id=uuid4(),
        c=concept,
        u=alice,
    )

    async def seen(user_id: UUID) -> list[str]:
        async with rig.app.user_tx(user_id) as uow:
            result = await uow.session.execute(
                text("SELECT stem FROM questions WHERE concept_id = :c ORDER BY stem"),
                {"c": concept},
            )
            return [row.stem for row in result]

    assert await seen(alice) == ["alice only", "stock 0"]
    assert await seen(bob) == ["stock 0"]
    with pytest.raises(DBAPIError):
        async with rig.app.user_tx(alice) as uow:
            await uow.session.execute(
                text("UPDATE questions SET status = 'rejected' WHERE concept_id = :c"),
                {"c": concept},
            )
    insert = text(
        "INSERT INTO questions (id, concept_id, owner_user_id, status, level, kind, stem, rubric,"
        " key_point_ids, prompt_id, model, created_at)"
        " VALUES (gen_random_uuid(), :c, :owner, 'draft', 'recall', 'free_text', 'x', '[]',"
        " ARRAY['k'], 'p', 'm', now())"
    )
    for owner in (None, alice):  # a shared row, and a row of its own
        with pytest.raises(DBAPIError):
            async with rig.app.user_tx(alice) as uow:
                await uow.session.execute(insert, {"c": concept, "owner": owner})


async def test_the_content_role_writes_only_shared_rows(rig: Rig) -> None:
    concept = await rig.concept()
    user_id = await rig.user()
    with pytest.raises(DBAPIError):
        async with rig.content.content_tx() as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO questions (id, concept_id, owner_user_id, status, level, kind,"
                    " stem, rubric, key_point_ids, prompt_id, model, created_at)"
                    " VALUES (gen_random_uuid(), :c, :u, 'draft', 'recall', 'free_text', 'x',"
                    " '[]', ARRAY['k'], 'p', 'm', now())"
                ),
                {"c": concept, "u": user_id},
            )


async def test_a_passing_error_hands_the_fill_back_and_the_retry_takes_it(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    flaky = rig.filler_with(RaisingGateway(OSError("blip")), transient=(OSError,))

    with pytest.raises(OSError, match="blip"):
        await flaky.run(fill_id)

    assert await rig.fill_status(fill_id) == ("running", None)
    assert await rig.lease_token(fill_id) is None
    rig.clock_now += timedelta(minutes=10)
    assert await rig.filler(Scripted()).run(fill_id) == "done"


async def test_an_error_that_is_not_passing_fails_the_fill_and_raises(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    broken = rig.filler_with(RaisingGateway(KeyError("bug")), transient=(OSError,))

    with pytest.raises(KeyError):
        await broken.run(fill_id)

    assert await rig.fill_status(fill_id) == ("failed", "generation_failed")


async def test_a_worker_that_lost_its_lease_stores_nothing(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    adapter = Scripted()
    original = adapter.complete

    async def slow(request: LlmRequest) -> Completion:
        answer = await original(request)
        rig.clock_now += timedelta(hours=1)  # the lease ran out while the model answered
        return answer

    adapter.complete = slow  # type: ignore[method-assign]

    assert await rig.filler(adapter).run(fill_id) == "lease_lost"
    assert await rig.questions(concept) == []


async def test_a_failed_check_leaves_the_drafts_and_the_retry_settles_them(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    adapter = Scripted()
    adapter.fail_check = True

    with pytest.raises(CheckFailedError):
        await rig.filler(adapter).run(fill_id)

    assert await rig.fill_status(fill_id) == ("running", None)
    assert await rig.lease_token(fill_id) is None
    assert {row.status for row in await rig.questions(concept)} == {"draft"}

    adapter.fail_check = False
    rig.clock_now += timedelta(minutes=10)
    assert await rig.filler(adapter).run(fill_id) == "done"
    assert adapter.generate_calls == 1  # the retry did not generate again
    assert sorted(row.status for row in await rig.questions(concept)) == [
        "checked",
        "checked",
        "checked",
        "checked",
        "checked",
        "rejected",
    ]


async def test_a_fill_that_already_holds_drafts_does_not_generate_again(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)
    adapter = Scripted()
    adapter.fail_check = True
    with pytest.raises(CheckFailedError):
        await rig.filler(adapter).run(fill_id)
    before = len(await rig.questions(concept))

    adapter.fail_check = False
    rig.clock_now += timedelta(minutes=10)
    await rig.filler(adapter).run(fill_id)

    assert len(await rig.questions(concept)) == before == 6
    assert adapter.generate_calls == 1


async def test_the_sweeper_leaves_a_live_fill_alone(rig: Rig) -> None:
    concept = await rig.concept()
    fill_id = await rig.fill_row(concept)

    await sweep_expired_fills(sched_db=rig.sched, content_db=rig.content, now=rig.clock_now)

    assert await rig.fill_status(fill_id) == ("running", None)
