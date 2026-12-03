"""Map builds: the job row behind a base-map build, and the scheduler's id-only view.

`map_builds` is shared (no user column, no row-level security): one build runs per topic concept
(`map_builds_one_running`). A row is created `running` with a short lease the worker takes over
(`lease_token`, renewed while it works); a sweeper marks an expired lease `failed`. The app role
creates rows (the same transaction that claims the user's new-map allowance); only the content
role updates them (AD-10, AD-14). `synapse_sched` is the sweepers' role: it reads the id-only view
`pending_jobs` and nothing else, so it can find work but not read it (AD-22).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE map_builds (
        id uuid PRIMARY KEY,
        topic_concept_id uuid NOT NULL REFERENCES concepts (id),
        status text NOT NULL,
        idempotency_key text NOT NULL,
        lease_until timestamptz NOT NULL,
        lease_token uuid,
        traceparent text,
        request_id text,
        base_map_id uuid REFERENCES base_maps (id),
        error_code text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT map_builds_status CHECK (status IN ('running', 'done', 'failed')),
        CONSTRAINT map_builds_idempotency UNIQUE (idempotency_key),
        CONSTRAINT map_builds_done CHECK ((status = 'done') = (base_map_id IS NOT NULL)),
        CONSTRAINT map_builds_failed CHECK ((status = 'failed') = (error_code IS NOT NULL)),
        CONSTRAINT map_builds_ended CHECK ((status = 'running') = (ended_at IS NULL))
    )
    """,
    "CREATE UNIQUE INDEX map_builds_one_running ON map_builds (topic_concept_id)"
    " WHERE status = 'running'",
    "CREATE INDEX map_builds_concept ON map_builds (topic_concept_id, created_at)",
    "GRANT SELECT, INSERT ON map_builds TO synapse_app",
    "GRANT SELECT ON map_builds TO synapse_content",
    "GRANT UPDATE (status, lease_until, lease_token, base_map_id, error_code, ended_at)"
    " ON map_builds TO synapse_content",
    """
    CREATE VIEW pending_jobs AS
        SELECT 'map_build'::text AS kind, id, lease_until FROM map_builds WHERE status = 'running'
    """,
    "GRANT SELECT ON pending_jobs TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW pending_jobs",
    "DROP TABLE map_builds",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
