"""Calibration on a topic: the answers and the depth they gave (AD-10).

Both columns stay empty until the learner answers or skips. `shown_depth` says how deep the map
is shown; the base map itself is never touched. `user_topics` is already owner-only (RLS), so
nothing changes in its policy; the app role may update just these two columns.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE user_topics ADD COLUMN calibration jsonb",
    "ALTER TABLE user_topics ADD COLUMN shown_depth smallint",
    """
    ALTER TABLE user_topics ADD CONSTRAINT user_topics_calibrated CHECK (
        (calibration IS NULL) = (shown_depth IS NULL) AND (shown_depth IS NULL OR shown_depth >= 1)
    )
    """,
    "GRANT UPDATE (calibration, shown_depth) ON user_topics TO synapse_app",
]

DOWNGRADE = [
    "ALTER TABLE user_topics DROP CONSTRAINT user_topics_calibrated",
    "ALTER TABLE user_topics DROP COLUMN shown_depth",
    "ALTER TABLE user_topics DROP COLUMN calibration",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
