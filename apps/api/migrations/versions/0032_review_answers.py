"""Review answers: a free-text review that waits for its grade keeps the evidence it will write.

`pending_grades.evidence` says which evidence a grade writes when the grader runs later: `check`
(the default, as before), `probe`, `quick`, or `review`. A review's grade is a `review` event, so
the card is rescheduled by the grade that finally comes back, not written as a check.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE pending_grades ADD COLUMN evidence text NOT NULL DEFAULT 'check'",
    "ALTER TABLE pending_grades ADD CONSTRAINT pending_grades_evidence"
    " CHECK (evidence IN ('check', 'probe', 'quick', 'review'))",
]

DOWNGRADE = [
    # A pending review cannot be graded as anything else, so it is dropped with the column.
    "DELETE FROM pending_grades WHERE evidence = 'review'",
    "ALTER TABLE pending_grades DROP CONSTRAINT pending_grades_evidence",
    "ALTER TABLE pending_grades DROP COLUMN evidence",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
