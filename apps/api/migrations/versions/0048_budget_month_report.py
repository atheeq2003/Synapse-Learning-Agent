"""The monthly cost report's read of settled spend, per user.

`budget_accounts` holds only the current month's counters, so a past month's spend is read from
the ledger: the `settle` rows of the user accounts (the instance account is left out) that were
written in the month. The function returns the user id and the summed micro-USD and nothing else.
It is SECURITY DEFINER, owned by the migrate role, and granted only to `synapse_sched`, the role
that already reads the id-only job views. The report's caller turns the ids into `user_ref`s and
never prints them.

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE FUNCTION budget_settled_in_month(first_moment timestamptz, next_moment timestamptz)
    RETURNS TABLE (user_id uuid, settled_musd bigint)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$
        SELECT l.user_id, sum(l.amount_musd)::bigint
        FROM public.budget_ledger l
        JOIN public.budget_accounts a ON a.id = l.account_id
        WHERE a.kind = 'user' AND l.kind = 'settle'
          AND l.created_at >= first_moment AND l.created_at < next_moment
        GROUP BY l.user_id
    $$
    """,
    "REVOKE ALL ON FUNCTION budget_settled_in_month(timestamptz, timestamptz) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION budget_settled_in_month(timestamptz, timestamptz) TO synapse_sched",
]

DOWNGRADE = [
    "DROP FUNCTION budget_settled_in_month(timestamptz, timestamptz)",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
