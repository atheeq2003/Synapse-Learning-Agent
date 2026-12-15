"""Fill the question bank: generate with `large`, check each MCQ key with `small`.

`QuestionFiller.run(fill_id)` takes a `running` fill row, writes the questions it generates as
`draft` shared rows, then settles each draft: a multiple-choice key is checked by a separate
`small`-role prompt and a failed check sets `rejected`; a free-text question has no key and is
`checked` once its rubric parsed. Only `checked` questions are ever served. No transaction is open
while the model answers; stores run under a lease fence. A fill that is delivered twice finds the
drafts of the first run and only settles what is still a draft, so nothing is written twice.

`after_map_commit` is the hook the base-map builder calls: it creates a fill row for each concept
of the new map that has none yet, then sends the job messages.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.errors import DomainError
from synapse.graph import service as graph
from synapse.learning import fills
from synapse.learning.core.generation import GeneratedQuestion, GeneratedQuestions, KeyCheck
from synapse.learning.core.questions import FILL_QUEUE_GRACE_SECONDS
from synapse.platform.db import ContentDatabase, SchedDatabase
from synapse.platform.ids import new_id
from synapse.platform.jobs import trace_headers
from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.gateway import LlmGateway

log = structlog.get_logger("synapse.learning")
tracer = trace.get_tracer("synapse.learning")

GENERATE_PROMPT: Final = "question_generate@v1"
CHECK_PROMPT: Final = "question_check@v1"
# A fill is a handful of model calls; one lease covers it, and a late worker stores nothing.
LEASE_SECONDS: Final = 600.0
QUEUE_GRACE: Final = timedelta(seconds=FILL_QUEUE_GRACE_SECONDS)
RETRY_GRACE: Final = timedelta(minutes=5)
SWEEP_BATCH: Final = 100


class CommittedMap(Protocol):
    """What the hook needs of a new base map: its id. The graph module's `MapCommitted` and
    `WrittenMap` both fit."""

    @property
    def base_map_id(self) -> UUID: ...


class CheckFailedError(Exception):
    """A key-check call failed. The drafts stay as they are, so a retry of the fill settles them."""


Outcome = Literal["done", "failed", "skipped", "lease_lost"]
FailureCode = Literal["breaker_open", "budget_exceeded", "generation_failed"]
# `send(fill_id, traceparent, request_id)` sends the job message for one fill row.
Dispatch = Callable[[UUID, str | None, str | None], Awaitable[None]]


def _failure_code(error: Exception) -> FailureCode:
    if isinstance(error, BreakerOpenError):
        return "breaker_open"
    if isinstance(error, BudgetExceededError):
        return "budget_exceeded"
    return "generation_failed"


def _numbered(options: tuple[str, ...]) -> str:
    return "\n".join(f"{index}: {option}" for index, option in enumerate(options))


class QuestionFiller:
    def __init__(
        self,
        *,
        content_db: ContentDatabase,
        gateway: LlmGateway,
        clock: Callable[[], datetime],
        lease_seconds: float = LEASE_SECONDS,
        transient: tuple[type[Exception], ...] = (),
    ) -> None:
        self._content_db = content_db
        self._gateway = gateway
        self._clock = clock
        self._lease = timedelta(seconds=lease_seconds)
        self._transient = transient

    async def run(self, fill_id: UUID) -> Outcome:
        """Do one fill. Does nothing when the row is done, failed or held by a live lease.

        A passing infrastructure error (`transient`) or a failed key check hands the row back
        and re-raises, so the task's retry can take it and settle the drafts; any other unexpected
        error fails the fill and re-raises.
        """
        token = new_id()
        with tracer.start_as_current_span("question_fill.run"):
            now = self._clock()
            async with self._content_db.content_tx() as uow:
                concept_id = await fills.claim(uow.session, fill_id, token, now + self._lease, now)
            if concept_id is None:
                log.info("question_fill_skipped", fill_id=str(fill_id))
                return "skipped"
            try:
                return await self._fill(fill_id, token, concept_id)
            except CheckFailedError as error:
                async with self._content_db.content_tx() as uow:
                    await fills.release(uow.session, fill_id, token, self._clock() + RETRY_GRACE)
                log.warning(
                    "question_fill_check_retry", fill_id=str(fill_id), error=type(error).__name__
                )
                raise
            except (LlmError, DomainError) as error:
                await self._fail(fill_id, token, _failure_code(error))
                log.warning(
                    "question_fill_failed", fill_id=str(fill_id), error=type(error).__name__
                )
                return "failed"
            except self._transient as error:
                async with self._content_db.content_tx() as uow:
                    await fills.release(uow.session, fill_id, token, self._clock() + RETRY_GRACE)
                log.warning(
                    "question_fill_released", fill_id=str(fill_id), error=type(error).__name__
                )
                raise
            except Exception:
                await self._fail(fill_id, token, "generation_failed")
                raise

    async def _fill(self, fill_id: UUID, token: UUID, concept_id: UUID) -> Outcome:
        async with self._content_db.content_tx() as uow:
            words = await graph.concept_words(uow.session, concept_id)
            existing = await fills.existing_key_points(uow.session, concept_id)
            written = await fills.fill_question_count(uow.session, fill_id)
        if words is None:
            await self._fail(fill_id, token, "generation_failed")
            return "failed"
        name, description = words
        if written == 0:  # a redelivered fill keeps the drafts the first run wrote
            with tracer.start_as_current_span("question_fill.generate"):
                if await self._generate(fill_id, token, concept_id, name, description, existing):
                    return "lease_lost"
        with tracer.start_as_current_span("question_fill.check"):
            checked, rejected = await self._settle(fill_id, name)
        async with self._content_db.content_tx() as uow:
            finished = await fills.mark_done(uow.session, fill_id, token, self._clock())
        if not finished:
            log.warning("question_fill_lease_lost", fill_id=str(fill_id))
            return "lease_lost"
        log.info(
            "question_fill_done",
            fill_id=str(fill_id),
            concept_id=str(concept_id),
            checked=checked,
            rejected=rejected,
        )
        return "done"

    async def _generate(
        self,
        fill_id: UUID,
        token: UUID,
        concept_id: UUID,
        name: str,
        description: str,
        existing: list[str],
    ) -> bool:
        """Store the questions as drafts. True when the lease was lost and nothing was stored."""
        answer = await self._gateway.structured(
            GeneratedQuestions,
            GENERATE_PROMPT,
            {
                "concept": name,
                "description": description,
                "existing_key_points": "\n".join(existing) or "(none yet)",
            },
            shared=True,
        )
        rows = [_new_question(q) for q in answer.value.questions]
        now = self._clock()
        async with self._content_db.content_tx() as uow:
            if not await fills.hold(uow.session, fill_id, token, now):
                return True
            await fills.insert_drafts(
                uow.session,
                fill_id=fill_id,
                concept_id=concept_id,
                questions=rows,
                prompt_id=answer.result.prompt_id,
                model=answer.result.model,
                now=now,
            )
        return False

    async def _settle(self, fill_id: UUID, concept_name: str) -> tuple[int, int]:
        """Check every draft of the fill. Returns (checked, rejected)."""
        async with self._content_db.content_tx() as uow:
            drafts = await fills.drafts(uow.session, fill_id)
        checked = rejected = 0
        for draft in drafts:
            if draft.kind == "free_text" or draft.answer_index is None:
                status, prompt_id, model = "checked", None, None
            else:
                try:
                    verdict = await self._gateway.structured(
                        KeyCheck,
                        CHECK_PROMPT,
                        {
                            "concept": concept_name,
                            "stem": draft.stem,
                            "options": _numbered(draft.options),
                            "key": str(draft.answer_index),
                        },
                        shared=True,
                    )
                except LlmError as error:
                    raise CheckFailedError from error
                status = "checked" if verdict.value.passed else "rejected"
                prompt_id, model = verdict.result.prompt_id, verdict.result.model
            async with self._content_db.content_tx() as uow:
                await fills.settle(
                    uow.session,
                    draft.id,
                    status,  # type: ignore[arg-type]
                    check_prompt_id=prompt_id,
                    check_model=model,
                    now=self._clock(),
                )
            if status == "checked":
                checked += 1
            else:
                rejected += 1
        return checked, rejected

    async def _fail(self, fill_id: UUID, token: UUID, code: FailureCode) -> None:
        async with self._content_db.content_tx() as uow:
            await fills.mark_failed(uow.session, fill_id, token, code, self._clock())


def _new_question(question: GeneratedQuestion) -> fills.NewQuestion:
    return fills.NewQuestion(
        id=new_id(),
        level=question.level,
        kind=question.kind,
        stem=question.stem,
        options=question.options if question.kind == "mcq" else None,
        answer_index=question.answer_index,
        rubric=[point.model_dump() for point in question.rubric],
        key_point_ids=question.key_point_ids,
    )


async def create_fills_for_map(
    content_db: ContentDatabase,
    committed: CommittedMap,
    *,
    now: datetime,
    traceparent: str | None,
    request_id: str | None,
) -> list[UUID]:
    """A fill row for each concept of the new map that has no fill and no question yet.

    Returns the ids of the rows written, which are the ones that need a job message. Calling it
    again for the same map, or for a map that shares concepts, writes nothing new.
    """
    created: list[UUID] = []
    async with content_db.content_tx() as uow:
        for concept_id in await graph.map_concept_ids(uow.session, committed.base_map_id):
            if await fills.has_any(uow.session, concept_id):
                continue
            fill_id = new_id()
            written = await fills.insert_fill(
                uow.session,
                fill_id=fill_id,
                concept_id=concept_id,
                lease_until=now + QUEUE_GRACE,
                traceparent=traceparent,
                request_id=request_id,
                now=now,
                every_fill=True,
                cutoff=now,
            )
            if written:
                created.append(fill_id)
    return created


def after_map_commit(
    content_db: ContentDatabase, clock: Callable[[], datetime], dispatch: Dispatch
) -> Callable[[CommittedMap], Awaitable[None]]:
    """The hook for `MapBuilder.on_commit`: create the map's fills, then send their messages."""

    async def hook(committed: CommittedMap) -> None:
        headers = trace_headers()
        traceparent, request_id = headers.get("traceparent"), headers.get("request_id")
        created = await create_fills_for_map(
            content_db, committed, now=clock(), traceparent=traceparent, request_id=request_id
        )
        for fill_id in created:
            await dispatch(fill_id, traceparent, request_id)
        log.info(
            "question_fills_created", base_map_id=str(committed.base_map_id), fills=len(created)
        )

    return hook


async def sweep_expired_fills(
    *, sched_db: SchedDatabase, content_db: ContentDatabase, now: datetime, limit: int = SWEEP_BATCH
) -> int:
    """Fail every running fill whose lease ran out, so its concept can be filled again."""
    async with sched_db.system_tx() as system:
        ids = await fills.expired_ids(system.session, now, limit)
    failed = 0
    for fill_id in ids:
        async with content_db.content_tx() as uow:
            if await fills.fail_expired(uow.session, fill_id, now):
                failed += 1
                log.info("question_fill_expired", fill_id=str(fill_id))
    return failed
