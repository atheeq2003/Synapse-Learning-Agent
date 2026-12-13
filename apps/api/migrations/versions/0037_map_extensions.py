"""Extend depth: a learner's extra levels under one concept of their map.

`map_extensions` is one learner's request and its job row: one per learner, base map and concept
while it is running or done (a failed one may be asked again). `map_extension_nodes` and
`map_extension_edges` hold what it added, for that learner only. A node of an instance-key
extension names a shared concept (`concept_id` set; the concept and its prerequisite edges also
go to the shared graph). A node of a learner-key extension is private: `concept_id` is
NULL and the name is the learner's own, so nothing about it reaches the shared tables. Every
table here has `user_id` with row-level security.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE map_extensions (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        base_map_id uuid NOT NULL REFERENCES base_maps (id),
        parent_concept_id uuid NOT NULL REFERENCES concepts (id),
        depth integer NOT NULL,
        status text NOT NULL,
        key_kind text,
        lease_until timestamptz NOT NULL,
        lease_token uuid,
        prompt_id text,
        model text,
        error_code text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT map_extensions_depth CHECK (depth BETWEEN 1 AND 3),
        CONSTRAINT map_extensions_status CHECK (status IN ('running', 'done', 'failed')),
        CONSTRAINT map_extensions_key_kind
            CHECK (key_kind IS NULL OR key_kind IN ('instance', 'learner')),
        CONSTRAINT map_extensions_done_has_key CHECK (status <> 'done' OR key_kind IS NOT NULL),
        CONSTRAINT map_extensions_ended CHECK ((status = 'running') = (ended_at IS NULL)),
        CONSTRAINT map_extensions_failed CHECK ((status = 'failed') = (error_code IS NOT NULL))
    )
    """,
    # One active extension per learner, map and concept: a retry of a failed one is allowed.
    "CREATE UNIQUE INDEX map_extensions_one_active ON map_extensions"
    " (user_id, base_map_id, parent_concept_id) WHERE status IN ('running', 'done')",
    "CREATE INDEX map_extensions_base_map ON map_extensions (user_id, base_map_id)",
    """
    CREATE TABLE map_extension_nodes (
        extension_id uuid NOT NULL REFERENCES map_extensions (id) ON DELETE CASCADE,
        node_id uuid NOT NULL,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid REFERENCES concepts (id),
        name text NOT NULL,
        description text NOT NULL DEFAULT '',
        depth integer NOT NULL,
        position integer NOT NULL,
        PRIMARY KEY (extension_id, node_id),
        CONSTRAINT map_extension_nodes_name CHECK (length(btrim(name)) > 0),
        CONSTRAINT map_extension_nodes_depth CHECK (depth >= 1),
        CONSTRAINT map_extension_nodes_shared
            CHECK (concept_id IS NULL OR concept_id = node_id)
    )
    """,
    "CREATE INDEX map_extension_nodes_user ON map_extension_nodes (user_id)",
    """
    CREATE TABLE map_extension_edges (
        extension_id uuid NOT NULL REFERENCES map_extensions (id) ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        src_id uuid NOT NULL,
        dst_id uuid NOT NULL,
        PRIMARY KEY (extension_id, src_id, dst_id),
        CONSTRAINT map_extension_edges_not_self CHECK (src_id <> dst_id)
    )
    """,
    "CREATE INDEX map_extension_edges_user ON map_extension_edges (user_id)",
    "ALTER TABLE map_extensions ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY map_extensions_owner ON map_extensions
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "ALTER TABLE map_extension_nodes ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY map_extension_nodes_owner ON map_extension_nodes
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "ALTER TABLE map_extension_edges ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY map_extension_edges_owner ON map_extension_edges
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON map_extensions TO synapse_app",
    "GRANT UPDATE (status, key_kind, lease_until, lease_token, prompt_id, model, error_code,"
    " ended_at) ON map_extensions TO synapse_app",
    "GRANT SELECT, INSERT ON map_extension_nodes TO synapse_app",
    "GRANT SELECT, INSERT ON map_extension_edges TO synapse_app",
    # Account deletion removes a learner's rows as the maintenance role (memory.registry).
    "GRANT SELECT, DELETE ON map_extensions TO synapse_maint",
    "GRANT SELECT, DELETE ON map_extension_nodes TO synapse_maint",
    "GRANT SELECT, DELETE ON map_extension_edges TO synapse_maint",
]

DOWNGRADE = [
    "DROP TABLE map_extension_edges",
    "DROP TABLE map_extension_nodes",
    "DROP TABLE map_extensions",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
