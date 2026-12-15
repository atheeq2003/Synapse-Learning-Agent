"""A learner can discard a proposed study plan.

`study_plans.status` gains `discarded`. A discarded plan is kept (its run's row and the plan stay
as the run stored them) and is never shown again; only a `proposed` plan can be discarded, which
the service checks. The app role already holds `UPDATE (status, accepted_at)` on the table, so no
grant changes.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE study_plans DROP CONSTRAINT study_plans_status",
    """
    ALTER TABLE study_plans
        ADD CONSTRAINT study_plans_status CHECK (status IN ('proposed', 'accepted', 'discarded'))
    """,
]

DOWNGRADE = [
    "UPDATE study_plans SET status = 'proposed' WHERE status = 'discarded'",
    "ALTER TABLE study_plans DROP CONSTRAINT study_plans_status",
    """
    ALTER TABLE study_plans
        ADD CONSTRAINT study_plans_status CHECK (status IN ('proposed', 'accepted'))
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
