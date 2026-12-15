"""The versioned API: every documented route lives under `/v1`."""

from typing import Any, Final

from fastapi import APIRouter

from synapse.http.problems import Problem
from synapse.http.v1 import (
    agent_runs,
    answers,
    audit,
    auth,
    dashboard,
    explain_back,
    exports,
    extensions,
    instance,
    llm_keys,
    map_stream,
    me,
    memory,
    oauth,
    plans,
    probes,
    quick_checks,
    reminders,
    resets,
    reviews,
    scores,
    sessions,
    status,
    streak,
    threads,
    topics,
    usage,
    verifications,
)

# Documented on every `/v1` route. Declaring `default` also stops FastAPI from adding its own
# 422 schema: validation errors are problems too.
PROBLEM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    "default": {"model": Problem, "description": "Problem (RFC 9457 problem+json)"},
}

# Every route is limited (config/limits.yaml). A router of signed-in routes is limited as `read`
# (GET and HEAD) or `write` (the rest), per address and per user, by its module; routes with a
# tighter rule (map generation, LLM calls, exports) add their own on top.
router = APIRouter(prefix="/v1", responses=PROBLEM_RESPONSES)
router.include_router(instance.router)
# Sign-in and the other anonymous auth routes limit themselves (per address, and per account where
# the body names one); sign-out is signed in and limits itself too.
router.include_router(auth.router)
router.include_router(oauth.router)
router.include_router(me.router)
router.include_router(sessions.router)
router.include_router(audit.router)
router.include_router(status.router)
router.include_router(map_stream.router)
router.include_router(agent_runs.router)
router.include_router(plans.router)
router.include_router(extensions.router)
router.include_router(topics.router)
router.include_router(answers.router)
router.include_router(usage.router)
router.include_router(verifications.router)
router.include_router(probes.router)
router.include_router(quick_checks.router)
router.include_router(explain_back.router)
router.include_router(threads.router)
router.include_router(memory.router)
router.include_router(exports.router)
router.include_router(resets.router)
router.include_router(llm_keys.router)
router.include_router(scores.router)
router.include_router(reviews.router)
router.include_router(dashboard.router)
router.include_router(streak.router)
router.include_router(reminders.router)
