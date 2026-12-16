"""The demo account: a pre-auth lookup for its id, and the sweeper views skip it.

A visitor has no user yet, so `auth_demo_user_id()` (SECURITY DEFINER, owned by the migrate role,
like the sign-in lookups in 0002) returns the id of the `is_demo` account and nothing else. The
four sweeper views that did not yet leave demo users out now do: grading retries, stale streamed
messages, open relate plans and expired agent runs. The others already skipped them (0021, 0023,
0024, 0033). The map-build view has no user column, and a visitor cannot start a build.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE FUNCTION auth_demo_user_id() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$ SELECT id FROM public.users WHERE is_demo ORDER BY created_at, id LIMIT 1 $$
    """,
    "REVOKE ALL ON FUNCTION auth_demo_user_id() FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION auth_demo_user_id() TO synapse_app",
    """
    CREATE OR REPLACE VIEW due_pending_grades AS
        SELECT p.id, p.user_id, p.next_attempt_at
        FROM pending_grades p JOIN users u ON u.id = p.user_id
        WHERE p.status = 'pending' AND u.status = 'active' AND NOT u.is_demo
    """,
    """
    CREATE OR REPLACE VIEW stale_streaming_messages AS
        SELECT m.id, m.user_id, m.updated_at
        FROM messages m JOIN users u ON u.id = m.user_id
        WHERE m.status = 'streaming' AND NOT u.is_demo
    """,
    """
    CREATE OR REPLACE VIEW open_relate_plans AS
        SELECT r.id, r.user_id
        FROM relate_plans r JOIN users u ON u.id = r.user_id
        WHERE r.status <> 'done' AND NOT u.is_demo
    """,
    """
    CREATE OR REPLACE VIEW expired_agent_runs AS
        SELECT a.id, a.user_id, a.lease_until
        FROM agent_runs a JOIN users u ON u.id = a.user_id
        WHERE a.status IN ('queued', 'running') AND NOT u.is_demo
    """,
]

DOWNGRADE = [
    """
    CREATE OR REPLACE VIEW expired_agent_runs AS
        SELECT id, user_id, lease_until FROM agent_runs
        WHERE status IN ('queued', 'running')
    """,
    """
    CREATE OR REPLACE VIEW open_relate_plans AS
        SELECT id, user_id FROM relate_plans WHERE status <> 'done'
    """,
    """
    CREATE OR REPLACE VIEW stale_streaming_messages AS
        SELECT id, user_id, updated_at FROM messages WHERE status = 'streaming'
    """,
    """
    CREATE OR REPLACE VIEW due_pending_grades AS
        SELECT p.id, p.user_id, p.next_attempt_at
        FROM pending_grades p JOIN users u ON u.id = p.user_id
        WHERE p.status = 'pending' AND u.status = 'active'
    """,
    "DROP FUNCTION auth_demo_user_id()",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
