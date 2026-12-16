"""Unlinking on a password reset, and stopping an account's agent runs on deletion.

The app role may unlink a provider account of its own user. A password reset removes the provider
accounts that were linked while the address was still unproven, so the provider cannot sign in
again after the owner takes the account back. The row policy on `oauth_accounts` already limits
every statement to the signed-in user's rows, so the grant adds no reach beyond the user's links.

The maintenance role may end an account's agent runs (ask a running one to stop, end a queued
one) before its rows are deleted, so a run cannot write after the account is gone.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_STOP_COLUMNS = (
    "cancel_requested, status, stop_reason, cancelled, ended_at, lease_until, updated_at"
)

UPGRADE = [
    "GRANT DELETE ON oauth_accounts TO synapse_app",
    f"GRANT UPDATE ({RUN_STOP_COLUMNS}) ON agent_runs TO synapse_maint",
]

DOWNGRADE = [
    f"REVOKE UPDATE ({RUN_STOP_COLUMNS}) ON agent_runs FROM synapse_maint",
    "REVOKE DELETE ON oauth_accounts FROM synapse_app",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
