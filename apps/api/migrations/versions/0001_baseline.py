"""Baseline: the function row-level security policies use to read the current user.

Revision ID: 0001
Revises:
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Unset and reset (`''` after a SET LOCAL ends) both mean NULL, which matches no rows.
    op.execute(
        """
        CREATE FUNCTION app_current_user_id() RETURNS uuid
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION app_current_user_id() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION app_current_user_id() TO synapse_app")
    op.execute("GRANT SELECT ON alembic_version TO synapse_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON alembic_version FROM synapse_app")
    op.execute("DROP FUNCTION app_current_user_id()")
