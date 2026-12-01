"""Sign-in sessions under row-level security, and the pre-auth lookup that finds their user.

A session row holds only the SHA-256 of the cookie token. Before the request knows its user,
`auth_session_user_id` (SECURITY DEFINER, owned by the migrate role) maps a token hash to the
user id and nothing else; the session itself is then read and updated under `user_tx(id)`.
Sessions are revoked, never deleted: the app role has no DELETE grant.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE sessions (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        token_hash bytea NOT NULL,
        user_agent text,
        created_at timestamptz NOT NULL DEFAULT now(),
        last_seen_at timestamptz NOT NULL DEFAULT now(),
        revoked_at timestamptz,
        CONSTRAINT sessions_token_hash_key UNIQUE (token_hash),
        CONSTRAINT sessions_sha256 CHECK (octet_length(token_hash) = 32)
    )
    """,
    "CREATE INDEX sessions_active ON sessions (user_id) WHERE revoked_at IS NULL",
    "ALTER TABLE sessions ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY sessions_owner ON sessions
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON sessions TO synapse_app",
    "GRANT UPDATE (last_seen_at, revoked_at) ON sessions TO synapse_app",
    """
    CREATE FUNCTION auth_session_user_id(digest bytea) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$ SELECT user_id FROM public.sessions WHERE token_hash = digest $$
    """,
    "REVOKE ALL ON FUNCTION auth_session_user_id(bytea) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION auth_session_user_id(bytea) TO synapse_app",
]

DOWNGRADE = [
    "DROP FUNCTION auth_session_user_id(bytea)",
    "DROP TABLE sessions",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
