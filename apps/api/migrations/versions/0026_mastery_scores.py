"""Mastery scores and exact replay.

`knowledge_states.mastery` is the fixed-point score (parts per million) the mastery rules give
for the concept. `config_version` on evidence and states becomes a label, for example
`1+fsrs-6.3`, so the weights and the FSRS version that scored a row are visible. The pre-v0.3
rule keeps the label `0`. A new event kind, `downstream_mistake`, and a `difficulty` per event
(easy, medium or hard) join the log.

`graph_snapshots` keeps the prerequisite edges under each `graph_version`: a fingerprint of the
edge set (`learning.core.mastery.graph_fingerprint`). The version changes exactly when the graph
does, so a replay uses the graph each event was scored with. `rescores` is the job row for a
config change: one row per (config_version, scope), where the scope is every learner or the
learners with evidence on the named concepts and their dependents. `learning_evidence_index`
lets the rescore job list the learners who have evidence. It is a view owned by the migrate
role, as `pending_memory_resets` is, and it returns ids only.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "'check_answer', 'probe_answer', 'self_report', 'inferred_pass', 'chat_signal', 'memory_edit'"
)

UPGRADE = [
    "ALTER TABLE evidence_events ALTER COLUMN config_version TYPE text USING config_version::text",
    "ALTER TABLE knowledge_states ALTER COLUMN config_version TYPE text USING config_version::text",
    "ALTER TABLE evidence_events ALTER COLUMN graph_version TYPE bigint",
    "ALTER TABLE evidence_events ADD COLUMN difficulty text NOT NULL DEFAULT 'medium'",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_difficulty"
    " CHECK (difficulty IN ('easy', 'medium', 'hard'))",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}, 'downstream_mistake'))",
    "ALTER TABLE knowledge_states ADD COLUMN mastery integer NOT NULL DEFAULT 0",
    "ALTER TABLE knowledge_states ADD CONSTRAINT knowledge_states_mastery"
    " CHECK (mastery BETWEEN 0 AND 1000000)",
    """
    CREATE TABLE graph_snapshots (
        graph_version bigint PRIMARY KEY,
        edges jsonb NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT graph_snapshots_version CHECK (graph_version >= 1)
    )
    """,
    "GRANT SELECT, INSERT ON graph_snapshots TO synapse_app",
    "GRANT SELECT ON graph_snapshots TO synapse_maint",
    "GRANT SELECT ON edges TO synapse_maint",
    """
    CREATE TABLE rescores (
        id uuid PRIMARY KEY,
        config_version text NOT NULL,
        scope_key text NOT NULL,
        concept_ids uuid[],
        status text NOT NULL,
        users_done integer NOT NULL DEFAULT 0,
        error_code text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT rescores_status CHECK (status IN ('queued', 'running', 'done', 'failed')),
        CONSTRAINT rescores_ended CHECK ((status IN ('done', 'failed')) = (ended_at IS NOT NULL)),
        CONSTRAINT rescores_failed CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT rescores_users_done CHECK (users_done >= 0),
        CONSTRAINT rescores_key UNIQUE (config_version, scope_key)
    )
    """,
    "GRANT SELECT, INSERT ON rescores TO synapse_maint",
    "GRANT UPDATE (status, users_done, error_code, ended_at) ON rescores TO synapse_maint",
    "GRANT SELECT ON evidence_events TO synapse_maint",
    "GRANT INSERT ON knowledge_states TO synapse_maint",
    "GRANT UPDATE (mastery, config_version) ON knowledge_states TO synapse_maint",
    """
    CREATE VIEW learning_evidence_index AS
        SELECT DISTINCT user_id, concept_id FROM evidence_events
    """,
    "GRANT SELECT ON learning_evidence_index TO synapse_maint",
]

DOWNGRADE = [
    "REVOKE SELECT ON learning_evidence_index FROM synapse_maint",
    "DROP VIEW learning_evidence_index",
    "REVOKE UPDATE (mastery, config_version) ON knowledge_states FROM synapse_maint",
    "REVOKE INSERT ON knowledge_states FROM synapse_maint",
    "REVOKE SELECT ON evidence_events FROM synapse_maint",
    "REVOKE UPDATE (status, users_done, error_code, ended_at) ON rescores FROM synapse_maint",
    "REVOKE SELECT, INSERT ON rescores FROM synapse_maint",
    "DROP TABLE rescores",
    "REVOKE SELECT ON edges FROM synapse_maint",
    "REVOKE SELECT ON graph_snapshots FROM synapse_maint",
    "REVOKE SELECT, INSERT ON graph_snapshots FROM synapse_app",
    "DROP TABLE graph_snapshots",
    "ALTER TABLE knowledge_states DROP CONSTRAINT knowledge_states_mastery",
    "ALTER TABLE knowledge_states DROP COLUMN mastery",
    "DELETE FROM evidence_events WHERE kind = 'downstream_mistake'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}))",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_difficulty",
    "ALTER TABLE evidence_events DROP COLUMN difficulty",
    "ALTER TABLE knowledge_states ALTER COLUMN config_version TYPE integer"
    " USING CASE WHEN config_version = '0' THEN 0 ELSE 1 END",
    # Pre-0026 code wrote graph version 1 on every event, so the hashes become 1 again.
    "ALTER TABLE evidence_events ALTER COLUMN graph_version TYPE integer USING 1",
    "ALTER TABLE evidence_events ALTER COLUMN config_version TYPE integer"
    " USING CASE WHEN config_version = '0' THEN 0 ELSE 1 END",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
