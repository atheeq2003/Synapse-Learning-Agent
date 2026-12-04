"""Evidence and knowledge state: what each learner has shown they know (AD-3).

`evidence_events` is an append-only log. The app role can read and insert, and has no UPDATE or
DELETE. Each event has a per-user `seq` (the replay order), a key that makes a retry add nothing,
and the `config_version` and `graph_version` it was scored under. `knowledge_states` is the
current state per concept, derived from the log by `learning.core`; a concept with no row is
Unknown. Both tables belong to a user (RLS, owner policy).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE evidence_events (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        seq bigint NOT NULL,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        kind text NOT NULL,
        passed boolean NOT NULL,
        idempotency_key text NOT NULL,
        config_version integer NOT NULL,
        graph_version integer NOT NULL,
        occurred_at timestamptz NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT evidence_events_seq UNIQUE (user_id, seq),
        CONSTRAINT evidence_events_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT evidence_events_seq_positive CHECK (seq >= 1),
        CONSTRAINT evidence_events_kind CHECK (kind IN ('check_answer', 'probe_answer')),
        CONSTRAINT evidence_events_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE INDEX evidence_events_concept ON evidence_events (user_id, concept_id)",
    "ALTER TABLE evidence_events ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY evidence_events_owner ON evidence_events
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON evidence_events TO synapse_app",
    """
    CREATE TABLE knowledge_states (
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        state text NOT NULL,
        config_version integer NOT NULL,
        updated_seq bigint NOT NULL,
        updated_at timestamptz NOT NULL,
        PRIMARY KEY (user_id, concept_id),
        CONSTRAINT knowledge_states_state CHECK (state IN ('unknown', 'known'))
    )
    """,
    "ALTER TABLE knowledge_states ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY knowledge_states_owner ON knowledge_states
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT, UPDATE ON knowledge_states TO synapse_app",
]

DOWNGRADE = [
    "DROP TABLE knowledge_states",
    "DROP TABLE evidence_events",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
