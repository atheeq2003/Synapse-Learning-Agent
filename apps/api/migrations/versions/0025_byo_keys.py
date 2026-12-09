"""Learner keys: a learner saves their own LLM provider key, encrypted, for their own calls.

`byo_keys` holds one row per learner and provider. The key is sealed with AES-256-GCM under the
instance's key-encryption key: `key_version` names that key, `nonce` is the random 12-byte nonce,
`ciphertext` holds the sealed key with its tag. `last_four` and `created_at` are what the API
shows. `first_used_at` is set on the first call that used the key, and `saved_request_key` holds
the idempotency key of the last save so a retry writes nothing. The app role reads, writes and
deletes its own rows; the maintenance role deletes them when an account is removed. The audit log
gains three event types, none with personal data.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit', 'export_requested', 'export_downloaded', 'memory_reset'"
)

UPGRADE = [
    """
    CREATE TABLE byo_keys (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        provider text NOT NULL,
        key_version smallint NOT NULL,
        nonce bytea NOT NULL,
        ciphertext bytea NOT NULL,
        last_four text NOT NULL,
        created_at timestamptz NOT NULL,
        first_used_at timestamptz,
        saved_request_key text,
        CONSTRAINT byo_keys_provider CHECK (provider IN ('anthropic')),
        CONSTRAINT byo_keys_nonce CHECK (octet_length(nonce) = 12),
        CONSTRAINT byo_keys_last_four CHECK (char_length(last_four) BETWEEN 1 AND 4),
        CONSTRAINT byo_keys_version CHECK (key_version >= 1),
        CONSTRAINT byo_keys_user_provider UNIQUE (user_id, provider)
    )
    """,
    "ALTER TABLE byo_keys ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY byo_keys_owner ON byo_keys
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT, UPDATE, DELETE ON byo_keys TO synapse_app",
    "GRANT SELECT, DELETE ON byo_keys TO synapse_maint",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({OLD_TYPES}, 'byo_key_saved', 'byo_key_first_used', 'byo_key_deleted'))",
]

DOWNGRADE = [
    "DELETE FROM audit_events WHERE event_type IN"
    " ('byo_key_saved', 'byo_key_first_used', 'byo_key_deleted')",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({OLD_TYPES}))",
    "DROP TABLE byo_keys",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
