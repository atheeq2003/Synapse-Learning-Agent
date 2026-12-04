"""Probes: the optional one-minute check that skips what a learner already knows.

A probe belongs to one user and one topic. It asks one checked question on each of 3 to 5
concepts, most advanced first; `probe_items` holds those concepts, questions and what became of
each. The answers are the ordinary `check_answers` rows. `inferred_pass` becomes a kind of
evidence event: the probe records one per prerequisite of a concept the learner passed.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    " CHECK (kind IN ('check_answer', 'probe_answer', 'self_report', 'inferred_pass'))",
    """
    CREATE TABLE probes (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        topic_id uuid NOT NULL REFERENCES user_topics (id) ON DELETE CASCADE,
        status text NOT NULL,
        idempotency_key text NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT probes_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT probes_status CHECK (status IN ('active', 'done', 'dropped')),
        CONSTRAINT probes_ended CHECK ((status <> 'active') = (ended_at IS NOT NULL)),
        CONSTRAINT probes_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE UNIQUE INDEX probes_active ON probes (user_id, topic_id) WHERE status = 'active'",
    "CREATE INDEX probes_topic ON probes (user_id, topic_id, created_at)",
    """
    CREATE TABLE probe_items (
        probe_id uuid NOT NULL REFERENCES probes (id) ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        position integer NOT NULL,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        question_id uuid NOT NULL REFERENCES questions (id),
        outcome text NOT NULL DEFAULT 'pending',
        PRIMARY KEY (probe_id, position),
        CONSTRAINT probe_items_outcome
            CHECK (outcome IN ('pending', 'passed', 'failed', 'skipped')),
        CONSTRAINT probe_items_concept UNIQUE (probe_id, concept_id)
    )
    """,
    "CREATE INDEX probe_items_user ON probe_items (user_id)",
    "ALTER TABLE probes ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY probes_owner ON probes
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "ALTER TABLE probe_items ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY probe_items_owner ON probe_items
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON probes TO synapse_app",
    "GRANT UPDATE (status, updated_at, ended_at) ON probes TO synapse_app",
    "GRANT SELECT, INSERT ON probe_items TO synapse_app",
    "GRANT UPDATE (outcome) ON probe_items TO synapse_app",
]

DOWNGRADE = [
    "DROP TABLE probe_items",
    "DROP TABLE probes",
    "DELETE FROM evidence_events WHERE kind = 'inferred_pass'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    "ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    " CHECK (kind IN ('check_answer', 'probe_answer', 'self_report'))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
