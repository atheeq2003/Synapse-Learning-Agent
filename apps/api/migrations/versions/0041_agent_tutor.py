"""The tutor specialist's links: the concept a run is for, and the bank question a tutor reply asks.

`agent_runs.concept_id` names the concept a run is about (optional; a map run has none). A
`messages.question_id` names the checked question a tutor reply asks, so the thread can show it and
the learner's answer is graded through the ordinary answer route. Only an assistant message may
hold a question. Neither column is written by a route except the run start (`concept_id`) and the
tutor's stored exchange (`question_id`); both are inserted with the row, so no update grant changes.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    ALTER TABLE agent_runs
        ADD COLUMN concept_id uuid REFERENCES concepts (id)
    """,
    """
    ALTER TABLE messages
        ADD COLUMN question_id uuid REFERENCES questions (id),
        ADD CONSTRAINT messages_question_on_reply
            CHECK (question_id IS NULL OR role = 'assistant')
    """,
]

DOWNGRADE = [
    "ALTER TABLE messages DROP CONSTRAINT messages_question_on_reply",
    "ALTER TABLE messages DROP COLUMN question_id",
    "ALTER TABLE agent_runs DROP COLUMN concept_id",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
