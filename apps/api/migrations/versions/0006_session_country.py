"""A coarse place for each session, and the index the sessions page reads through.

`country` is a two-letter country code taken from a trusted proxy's header when the session
starts (never an IP address); it is null when there is none.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE sessions ADD COLUMN country text",
    "ALTER TABLE sessions ADD CONSTRAINT sessions_country CHECK (country ~ '^[A-Z]{2}$')",
    """
    CREATE INDEX sessions_newest ON sessions (user_id, created_at DESC, id DESC)
    WHERE revoked_at IS NULL
    """,
]

DOWNGRADE = [
    "DROP INDEX sessions_newest",
    "ALTER TABLE sessions DROP COLUMN country",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
