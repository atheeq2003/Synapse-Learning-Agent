"""The planner's links: a run's goal and daily time, and a study plan's status and start day.

`agent_runs.plan_due_on` and `plan_daily_minutes` hold a planning run's deadline and daily time
(both or neither; the time is checked against the same range the route accepts). `study_plans`
gets the daily time it was made for (`daily_minutes`), `status` (`proposed` after a run stores it,
`accepted` when the learner accepts it), the day the plan starts (`start_on`, day 1 of the plan)
and when it was accepted. The app role may change only `status` and `accepted_at`; the plan's
content is written once, when the run stores it. A run stores at most one plan (a partial unique
index on `run_id`).

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    ALTER TABLE agent_runs
        ADD COLUMN plan_due_on date,
        ADD COLUMN plan_daily_minutes smallint,
        ADD CONSTRAINT agent_runs_plan_shape CHECK (
            (plan_due_on IS NULL) = (plan_daily_minutes IS NULL)
            AND (plan_daily_minutes IS NULL OR plan_daily_minutes BETWEEN 15 AND 480))
    """,
    """
    ALTER TABLE study_plans
        ADD COLUMN daily_minutes smallint,
        ADD COLUMN status text NOT NULL DEFAULT 'proposed',
        ADD COLUMN start_on date,
        ADD COLUMN accepted_at timestamptz,
        ADD CONSTRAINT study_plans_daily CHECK (
            daily_minutes IS NULL OR daily_minutes BETWEEN 15 AND 480),
        ADD CONSTRAINT study_plans_status CHECK (status IN ('proposed', 'accepted')),
        ADD CONSTRAINT study_plans_accepted CHECK (
            (status = 'accepted') = (accepted_at IS NOT NULL))
    """,
    "CREATE UNIQUE INDEX study_plans_one_per_run ON study_plans (run_id) WHERE run_id IS NOT NULL",
    "GRANT UPDATE (status, accepted_at) ON study_plans TO synapse_app",
]

DOWNGRADE = [
    "REVOKE UPDATE (status, accepted_at) ON study_plans FROM synapse_app",
    "DROP INDEX study_plans_one_per_run",
    """
    ALTER TABLE study_plans
        DROP CONSTRAINT study_plans_accepted,
        DROP CONSTRAINT study_plans_status,
        DROP CONSTRAINT study_plans_daily,
        DROP COLUMN accepted_at,
        DROP COLUMN start_on,
        DROP COLUMN status,
        DROP COLUMN daily_minutes
    """,
    """
    ALTER TABLE agent_runs
        DROP CONSTRAINT agent_runs_plan_shape,
        DROP COLUMN plan_daily_minutes,
        DROP COLUMN plan_due_on
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
