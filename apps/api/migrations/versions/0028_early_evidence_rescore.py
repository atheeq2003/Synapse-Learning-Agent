"""Rescoring the evidence from before mastery scores.

`knowledge_states` gains the review card of a concept (FSRS stability and difficulty, the next due
date and the last review), all four set or none. A rescore starts the card of each concept that
comes out Learned. `rescores.known_not_learned` counts the concepts that were Known under the old
rule and are not Learned after the replay.

The maintenance role may now store a graph snapshot (the replay of early events needs one for
their placeholder graph version), read shared questions (the level of an early answer is on its
question) and read concept aliases (the count treats merged concepts as one).

`question_evidence_index` also lists the learners whose early answers were to a question, so a
retraction reaches them.

A rescore that finished before this revision started no cards and counted nothing, so its row is
queued again: the next `synapse rescore` of that version and scope runs it.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE knowledge_states ADD COLUMN stability_days double precision",
    "ALTER TABLE knowledge_states ADD COLUMN fsrs_difficulty double precision",
    "ALTER TABLE knowledge_states ADD COLUMN due_at timestamptz",
    "ALTER TABLE knowledge_states ADD COLUMN last_review timestamptz",
    "ALTER TABLE knowledge_states ADD CONSTRAINT knowledge_states_card CHECK ("
    "num_nulls(stability_days, fsrs_difficulty, due_at, last_review) IN (0, 4)"
    " AND (stability_days IS NULL OR stability_days > 0))",
    "ALTER TABLE rescores ADD COLUMN known_not_learned integer NOT NULL DEFAULT 0",
    "ALTER TABLE rescores ADD CONSTRAINT rescores_known_not_learned CHECK (known_not_learned >= 0)",
    "GRANT UPDATE (known_not_learned) ON rescores TO synapse_maint",
    "GRANT INSERT ON graph_snapshots TO synapse_maint",
    """
    CREATE POLICY questions_maint_shared_read ON questions FOR SELECT TO synapse_maint
        USING (owner_user_id IS NULL)
    """,
    "GRANT SELECT ON concept_aliases TO synapse_maint",
    """
    CREATE OR REPLACE VIEW question_evidence_index AS
        SELECT user_id, question_id FROM evidence_events WHERE question_id IS NOT NULL
        UNION
        SELECT a.user_id, a.question_id
        FROM check_answers a
        JOIN evidence_events e ON e.user_id = a.user_id AND e.seq = a.evidence_seq
        WHERE e.config_version = '0'
    """,
    "UPDATE rescores SET status = 'queued', users_done = 0, ended_at = NULL WHERE status = 'done'",
]

DOWNGRADE = [
    """
    CREATE OR REPLACE VIEW question_evidence_index AS
        SELECT DISTINCT user_id, question_id FROM evidence_events WHERE question_id IS NOT NULL
    """,
    "REVOKE SELECT ON concept_aliases FROM synapse_maint",
    "DROP POLICY questions_maint_shared_read ON questions",
    "REVOKE INSERT ON graph_snapshots FROM synapse_maint",
    "REVOKE UPDATE (known_not_learned) ON rescores FROM synapse_maint",
    "ALTER TABLE rescores DROP CONSTRAINT rescores_known_not_learned",
    "ALTER TABLE rescores DROP COLUMN known_not_learned",
    "ALTER TABLE knowledge_states DROP CONSTRAINT knowledge_states_card",
    "ALTER TABLE knowledge_states DROP COLUMN last_review",
    "ALTER TABLE knowledge_states DROP COLUMN due_at",
    "ALTER TABLE knowledge_states DROP COLUMN fsrs_difficulty",
    "ALTER TABLE knowledge_states DROP COLUMN stability_days",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
