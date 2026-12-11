"""Relate plans: the relate planner's result for one learner, concept and version.

A plan is the job row too. It is queued when a learner opens a thread on a concept, once
per learner, concept, graph version and config version. The worker claims it with a lease and
writes its result once: kind `relate` (an anchor, the message it was learned in, and the bridge
text) or `plain` (no anchor, with the reason code). `prompt_versions` names the prompt ids the
plan used; `model` is the model that drafted the bridge.

`open_relate_plans` is the id-and-owner view the scheduler may read to send a job.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE relate_plans (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        graph_version bigint NOT NULL,
        config_version integer NOT NULL,
        status text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        kind text,
        anchor_concept_id uuid REFERENCES concepts (id),
        source_message_id uuid REFERENCES messages (id) ON DELETE CASCADE,
        bridge_text text,
        prompt_versions jsonb NOT NULL DEFAULT '{}'::jsonb,
        model text,
        reason text,
        traceparent text,
        request_id text,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT relate_plans_key UNIQUE (user_id, concept_id, graph_version, config_version),
        CONSTRAINT relate_plans_status CHECK (status IN ('queued', 'running', 'done')),
        CONSTRAINT relate_plans_kind CHECK (kind IN ('relate', 'plain')),
        CONSTRAINT relate_plans_done CHECK ((status = 'done') = (kind IS NOT NULL)),
        CONSTRAINT relate_plans_relate CHECK (
            kind IS DISTINCT FROM 'relate'
            OR (anchor_concept_id IS NOT NULL AND source_message_id IS NOT NULL
                AND bridge_text IS NOT NULL)
        ),
        CONSTRAINT relate_plans_plain CHECK (
            kind IS DISTINCT FROM 'plain'
            OR (anchor_concept_id IS NULL AND source_message_id IS NULL AND bridge_text IS NULL)
        ),
        CONSTRAINT relate_plans_bridge_length
            CHECK (bridge_text IS NULL OR char_length(bridge_text) BETWEEN 1 AND 600),
        CONSTRAINT relate_plans_attempts CHECK (attempts >= 0)
    )
    """,
    "CREATE INDEX relate_plans_open ON relate_plans (updated_at) WHERE status <> 'done'",
    "ALTER TABLE relate_plans ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY relate_plans_owner ON relate_plans
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON relate_plans TO synapse_app",
    "GRANT UPDATE (status, attempts, kind, anchor_concept_id, source_message_id, bridge_text,"
    " prompt_versions, model, reason, updated_at) ON relate_plans TO synapse_app",
    "GRANT SELECT, DELETE ON relate_plans TO synapse_maint",
    # Ids only: the scheduler learns whose open plan it is sending, nothing else.
    """
    CREATE VIEW open_relate_plans AS
        SELECT id, user_id FROM relate_plans WHERE status <> 'done'
    """,
    "GRANT SELECT ON open_relate_plans TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW open_relate_plans",
    "DROP TABLE relate_plans",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
