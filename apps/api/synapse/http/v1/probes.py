"""The frontier probe: `GET` / `POST /v1/topics/{id}/probe`, `GET` / `DELETE /v1/probes/{id}`.

The offer says whether the one-minute check is ready; starting it picks 3 to 5 concepts where the
learner's knowledge most likely ends and one multiple-choice question on each. The questions are
answered through `POST /v1/questions/{id}/answers` with `probe_id`. The API decides every state
and says which concepts a pass proved and which a fail opened; the web only shows it.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, StringConstraints

from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession, csrf_header
from synapse.identity import service as identity
from synapse.learning import probes
from synapse.platform.settings import Settings

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])


class ProbeStartRequest(BaseModel):
    """The `idempotency_key` makes a retry safe: the same key returns the first probe."""

    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100)
    ]


class ProbeQuestion(BaseModel):
    """A question as the learner sees it: never the key or the rubric."""

    id: UUID
    level: Literal["recall", "apply", "transfer"]
    kind: Literal["mcq", "free_text"]
    stem: str
    options: list[str]


class ProbeItemOut(BaseModel):
    """One probed concept, in the order to ask. `pending` items carry their `question`. After
    `passed`, `inferred_concept_ids` are the prerequisites now Known; after `failed`,
    `opened_concept_ids` are the concepts below it that are still Unknown."""

    concept_id: UUID
    outcome: Literal["pending", "passed", "failed", "skipped"]
    question: ProbeQuestion | None
    inferred_concept_ids: list[UUID]
    opened_concept_ids: list[UUID]


class ProbeOut(BaseModel):
    id: UUID
    topic_id: UUID
    status: Literal["active", "done", "dropped"]
    items: list[ProbeItemOut]


class ProbeOffer(BaseModel):
    """`preparing`: fewer than 3 concepts have checked questions. `ready`: offer the check.
    `active`: one is open (`probe` holds it). `taken`: one was finished."""

    status: Literal["preparing", "ready", "active", "taken"]
    ready_concepts: int
    probe: ProbeOut | None


def _out(view: probes.View) -> ProbeOut:
    return ProbeOut(
        id=view.id,
        topic_id=view.topic_id,
        status=view.status,
        items=[
            ProbeItemOut(
                concept_id=i.concept_id,
                outcome=i.outcome,
                question=None
                if i.question is None
                else ProbeQuestion(
                    id=i.question.id,
                    level=i.question.level,
                    kind=i.question.kind,
                    stem=i.question.stem,
                    options=list(i.question.options),
                ),
                inferred_concept_ids=list(i.inferred_concept_ids),
                opened_concept_ids=list(i.opened_concept_ids),
            )
            for i in view.items
        ],
    )


def _max_depth(request: Request) -> int:
    settings: Settings = request.app.state.settings
    return settings.map_max_depth


@router.get("/topics/{topic_id}/probe", openapi_extra=effects("read"))
async def get_probe_offer(
    topic_id: UUID, request: Request, principal: CurrentSession
) -> ProbeOffer:
    """Is the 60-second check ready? 404 for a topic that is not yours."""
    found = await probes.offer(
        principal.uow, topic_id, max_depth=_max_depth(request), now=datetime.now(UTC)
    )
    return ProbeOffer(
        status=found.status,
        ready_concepts=found.ready_concepts,
        probe=None if found.probe is None else _out(found.probe),
    )


@router.post("/topics/{topic_id}/probe", openapi_extra=effects("write") | csrf_header())
async def post_probe(
    topic_id: UUID,
    body: ProbeStartRequest,
    request: Request,
    principal: CurrentSession,
    _limit: Annotated[Limit, Depends(rate_limited("answers", per_user=True))],
) -> ProbeOut:
    """Start the check. 403 `email_not_confirmed`, 404 for a topic that is not yours, 409
    `probe_not_ready` while fewer than 3 concepts have checked questions."""
    settings: Settings = request.app.state.settings
    await identity.require_confirmed_email(principal.uow, flags=settings.flags())
    view = await probes.start(
        principal.uow,
        topic_id,
        key=body.idempotency_key,
        max_depth=_max_depth(request),
        now=datetime.now(UTC),
    )
    return _out(view)


@router.get("/probes/{probe_id}", openapi_extra=effects("read"))
async def get_probe(probe_id: UUID, principal: CurrentSession) -> ProbeOut:
    """The probe now. 404 for an id that is not yours."""
    return _out(await probes.read(principal.uow, probe_id, now=datetime.now(UTC)))


@router.delete("/probes/{probe_id}", openapi_extra=effects("write") | csrf_header())
async def delete_probe(probe_id: UUID, principal: CurrentSession) -> ProbeOut:
    """ "Skip check": the probe ends and what was recorded stays. Safe to repeat. 404 for an id
    that is not yours."""
    return _out(await probes.drop(principal.uow, probe_id, now=datetime.now(UTC)))
