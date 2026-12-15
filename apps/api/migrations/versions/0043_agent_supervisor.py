"""The supervisor's model call is a step of its run: `agent_steps.specialist` accepts `supervisor`.

The supervisor is not a specialist and holds no state: its row records the counts, tokens and cost
of its one call, as the specialists' rows do. A run also records which specialist gave its answer,
so a reader labels the answer as the run did. The checks are added `NOT VALID` and then validated,
so no table scan runs under a lock. A downgrade is refused while supervisor steps exist: deleting
them would leave the run's step and cost counts wrong.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE agent_steps DROP CONSTRAINT agent_steps_specialist",
    """
    ALTER TABLE agent_steps
        ADD CONSTRAINT agent_steps_specialist CHECK (
            specialist IN ('supervisor', 'map', 'tutor', 'planner')) NOT VALID
    """,
    "ALTER TABLE agent_steps VALIDATE CONSTRAINT agent_steps_specialist",
    "ALTER TABLE agent_runs ADD COLUMN answer_specialist text",
    """
    ALTER TABLE agent_runs
        ADD CONSTRAINT agent_runs_answer_specialist CHECK (
            answer_specialist IN ('map', 'tutor', 'planner')) NOT VALID
    """,
    "ALTER TABLE agent_runs VALIDATE CONSTRAINT agent_runs_answer_specialist",
]

DOWNGRADE = [
    """
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM agent_steps WHERE specialist = 'supervisor') THEN
            RAISE EXCEPTION 'agent_steps holds supervisor rows: delete those runs first';
        END IF;
    END $$
    """,
    "ALTER TABLE agent_runs DROP CONSTRAINT agent_runs_answer_specialist",
    "ALTER TABLE agent_runs DROP COLUMN answer_specialist",
    "ALTER TABLE agent_steps DROP CONSTRAINT agent_steps_specialist",
    """
    ALTER TABLE agent_steps
        ADD CONSTRAINT agent_steps_specialist CHECK (
            specialist IN ('map', 'tutor', 'planner'))
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
