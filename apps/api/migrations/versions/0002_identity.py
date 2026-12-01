"""Identity: users and email tokens, both under row-level security, and two pre-auth lookups.

Before sign-in there is no user to scope a transaction to, so two SECURITY DEFINER functions,
owned by the migrate role, find the user an email address or a token hash belongs to. They return
only the id; everything else is read and written under `user_tx(id)`.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE users (
        id uuid PRIMARY KEY,
        email text NOT NULL,
        password_hash text NOT NULL,
        email_confirmed_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT users_email_key UNIQUE (email),
        CONSTRAINT users_email_normalized CHECK (email = lower(btrim(email)))
    )
    """,
    "ALTER TABLE users ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY users_owner ON users
        USING (id = app_current_user_id())
        WITH CHECK (id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON users TO synapse_app",
    "GRANT UPDATE (password_hash, email_confirmed_at, updated_at) ON users TO synapse_app",
    """
    CREATE TABLE email_tokens (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        purpose text NOT NULL,
        token_hash bytea NOT NULL,
        expires_at timestamptz NOT NULL,
        used_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT email_tokens_token_hash_key UNIQUE (token_hash),
        CONSTRAINT email_tokens_purpose CHECK (purpose IN ('confirm_email', 'reset_password')),
        CONSTRAINT email_tokens_sha256 CHECK (octet_length(token_hash) = 32)
    )
    """,
    """
    CREATE INDEX email_tokens_unused ON email_tokens (user_id, purpose)
        WHERE used_at IS NULL
    """,
    "ALTER TABLE email_tokens ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY email_tokens_owner ON email_tokens
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON email_tokens TO synapse_app",
    "GRANT UPDATE (used_at, updated_at) ON email_tokens TO synapse_app",
    """
    CREATE FUNCTION auth_user_id_by_email(address text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$ SELECT id FROM public.users WHERE email = lower(btrim(address)) $$
    """,
    """
    CREATE FUNCTION auth_user_id_by_token(digest bytea) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$ SELECT user_id FROM public.email_tokens WHERE token_hash = digest $$
    """,
    "REVOKE ALL ON FUNCTION auth_user_id_by_email(text) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION auth_user_id_by_token(bytea) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION auth_user_id_by_email(text) TO synapse_app",
    "GRANT EXECUTE ON FUNCTION auth_user_id_by_token(bytea) TO synapse_app",
]

DOWNGRADE = [
    "DROP FUNCTION auth_user_id_by_token(bytea)",
    "DROP FUNCTION auth_user_id_by_email(text)",
    "DROP TABLE email_tokens",
    "DROP TABLE users",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
