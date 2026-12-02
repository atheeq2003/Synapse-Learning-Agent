"""OAuth accounts, and users who have no password.

`oauth_accounts` links a user to one account at GitHub or Google. It is under row-level security
like the other user tables; the app role can read and insert rows, never change or delete them.
Before sign-in no user is known, so `auth_user_id_by_oauth` (SECURITY DEFINER, owned by the
migrate role) maps a provider account to the user id and nothing else.

A user who signed up with a provider has no password: `users.password_hash` may be NULL. The
downgrade puts NOT NULL back and so fails while such users exist; remove them first.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL",
    """
    CREATE TABLE oauth_accounts (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        provider text NOT NULL,
        provider_subject text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT oauth_accounts_provider CHECK (provider IN ('github', 'google')),
        CONSTRAINT oauth_accounts_subject_key UNIQUE (provider, provider_subject),
        CONSTRAINT oauth_accounts_user_provider_key UNIQUE (user_id, provider)
    )
    """,
    "ALTER TABLE oauth_accounts ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY oauth_accounts_owner ON oauth_accounts
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON oauth_accounts TO synapse_app",
    """
    CREATE FUNCTION auth_user_id_by_oauth(account_provider text, subject text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$
        SELECT user_id FROM public.oauth_accounts
        WHERE provider = account_provider AND provider_subject = subject
    $$
    """,
    "REVOKE ALL ON FUNCTION auth_user_id_by_oauth(text, text) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION auth_user_id_by_oauth(text, text) TO synapse_app",
]

DOWNGRADE = [
    "DROP FUNCTION auth_user_id_by_oauth(text, text)",
    "DROP TABLE oauth_accounts",
    "ALTER TABLE users ALTER COLUMN password_hash SET NOT NULL",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
