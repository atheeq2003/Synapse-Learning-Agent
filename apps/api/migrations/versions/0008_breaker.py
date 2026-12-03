"""Daily circuit breaker, new-map allowance and operator audit events.

`budget_daily_totals` holds one shared row per UTC day (reserved and settled micro-USD of the
whole instance); it is not user data and has no row-level security. `instance_settings` is one
shared row the operator writes (the breaker's limit); the app role can only read it.
`budget_map_allowance` counts the new uncached maps one user started on a UTC day (owner policy).
`audit_events` gains `actor_kind` so an operator action (CLI, no user) is told apart from an
anonymous attempt, and the event type `breaker_limit_set`.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed', 'oauth_linked'"  # noqa: E501

UPGRADE = [
    """
    CREATE TABLE budget_daily_totals (
        day date PRIMARY KEY,
        settled_musd bigint NOT NULL DEFAULT 0,
        reserved_musd bigint NOT NULL DEFAULT 0,
        updated_at timestamptz NOT NULL,
        CONSTRAINT budget_daily_settled CHECK (settled_musd >= 0),
        CONSTRAINT budget_daily_reserved CHECK (reserved_musd >= 0)
    )
    """,
    "GRANT SELECT, INSERT ON budget_daily_totals TO synapse_app",
    "GRANT UPDATE (settled_musd, reserved_musd, updated_at) ON budget_daily_totals TO synapse_app",
    """
    CREATE TABLE instance_settings (
        id smallint PRIMARY KEY DEFAULT 1,
        breaker_limit_musd bigint,
        updated_at timestamptz NOT NULL,
        CONSTRAINT instance_settings_one_row CHECK (id = 1),
        CONSTRAINT instance_settings_limit CHECK (breaker_limit_musd IS NULL OR breaker_limit_musd > 0)
    )
    """,  # noqa: E501
    "GRANT SELECT ON instance_settings TO synapse_app",
    """
    CREATE TABLE budget_map_allowance (
        user_id uuid NOT NULL,
        day date NOT NULL,
        used integer NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, day),
        CONSTRAINT budget_map_allowance_used CHECK (used >= 0)
    )
    """,
    "ALTER TABLE budget_map_allowance ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY budget_map_allowance_owner ON budget_map_allowance
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON budget_map_allowance TO synapse_app",
    "GRANT UPDATE (used) ON budget_map_allowance TO synapse_app",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    f"""
    ALTER TABLE audit_events ADD CONSTRAINT audit_events_type
        CHECK (event_type IN ({OLD_TYPES}, 'breaker_limit_set'))
    """,
    "ALTER TABLE audit_events ADD COLUMN actor_kind text NOT NULL DEFAULT 'user'",
    "UPDATE audit_events SET actor_kind = 'anonymous' WHERE actor_user_id IS NULL",
    """
    ALTER TABLE audit_events ADD CONSTRAINT audit_events_actor_kind CHECK (
        (actor_kind = 'user' AND actor_user_id IS NOT NULL)
        OR (actor_kind IN ('anonymous', 'operator') AND actor_user_id IS NULL)
    )
    """,
]

DOWNGRADE = [
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_actor_kind",
    "ALTER TABLE audit_events DROP COLUMN actor_kind",
    "DELETE FROM audit_events WHERE event_type = 'breaker_limit_set'",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type"
    f" CHECK (event_type IN ({OLD_TYPES}))",
    "DROP TABLE budget_map_allowance",
    "DROP TABLE instance_settings",
    "DROP TABLE budget_daily_totals",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
