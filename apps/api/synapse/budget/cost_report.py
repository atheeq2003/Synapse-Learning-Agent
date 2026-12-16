"""The monthly cost report: each user's settled budget spend against what Langfuse recorded.

Settled spend comes from the ledger through `synapse_sched` (`budget_settled_in_month`); traced
cost comes from Langfuse, one query per settled user, under that user's `user_ref`. Only counts
and the worst ratio leave this module: no user id, no `user_ref`.

A user that Langfuse knows about but that settled nothing in the month is not listed, because
the metrics API cannot list users. The report says so.
"""

import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.budget import repository
from synapse.budget.core.reconcile import Reconciliation, reconcile
from synapse.platform.db import SchedDatabase
from synapse.platform.llm.langfuse import CostReader

tracer = trace.get_tracer("synapse.budget")
log = structlog.get_logger("synapse.budget")
MONTH: Final = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """`YYYY-MM` to the first instant of that month and of the next one (UTC).

    Raises ValueError for anything else.
    """
    if MONTH.fullmatch(month) is None:
        raise ValueError("month must be YYYY-MM")
    year, number = int(month[:4]), int(month[5:])
    first = datetime(year, number, 1, tzinfo=UTC)
    if number == 12:
        return first, datetime(year + 1, 1, 1, tzinfo=UTC)
    return first, datetime(year, number + 1, 1, tzinfo=UTC)


async def settled_by_user(
    sched_db: SchedDatabase, first: datetime, next_month: datetime
) -> dict[UUID, int]:
    async with sched_db.system_tx() as system:
        return await repository.settled_in_month(system.session, first, next_month)


async def compare(
    settled: Mapping[UUID, int],
    reader: CostReader,
    *,
    ref_of: Callable[[UUID], str],
    first: datetime,
    next_month: datetime,
) -> Reconciliation:
    """Ask Langfuse for each settled user's cost and reconcile the two sides by `user_ref`."""
    with tracer.start_as_current_span("budget.cost_report"):
        settled_refs: dict[str, int] = {}
        traced: dict[str, int] = {}
        for user_id, amount in settled.items():
            ref = ref_of(user_id)
            settled_refs[ref] = amount
            traced[ref] = await reader.traced_musd(ref, first, next_month)
        result = reconcile(settled_refs, traced)
        log.info("cost_report_done", users=result.users, mismatched=len(result.mismatched))
        return result
