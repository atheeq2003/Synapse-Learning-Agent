"""The app role may record which specialist gave a run's answer.

Migration 0043 added the `answer_specialist` column, but the app role only holds column grants on
`agent_runs`, so finishing a run failed with a permission error. This grant lets the app role set
that one column, and nothing else new.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "GRANT UPDATE (answer_specialist) ON agent_runs TO synapse_app",
]

DOWNGRADE = [
    "REVOKE UPDATE (answer_specialist) ON agent_runs FROM synapse_app",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
