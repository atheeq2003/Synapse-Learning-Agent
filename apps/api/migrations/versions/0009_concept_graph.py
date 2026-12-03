"""Shared concept graph: concepts with embeddings, aliases, typed edges and base maps.

These tables hold shared content only: no user column, no row-level security (nothing in them
belongs to a user, AD-4). `synapse_app` reads them; only `synapse_content` writes them (AD-22).
`instance_settings` records which embedding model the stored vectors came from, so `/readyz`
can fail when the configured model differs. A concept alias maps an id that was retired (or
minted for a second name of the same idea) to the surviving concept; ids are never reused.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EDGE_TYPES = (
    "'prerequisite_of', 'part_of', 'similar_to', 'generalizes', 'contrasts_with', 'applies_to'"
)

UPGRADE = [
    """
    CREATE TABLE concepts (
        id uuid PRIMARY KEY,
        name text NOT NULL,
        description text NOT NULL DEFAULT '',
        embedding vector(384) NOT NULL,
        prompt_id text,
        model text,
        created_at timestamptz NOT NULL,
        CONSTRAINT concepts_name_not_blank CHECK (length(btrim(name)) > 0)
    )
    """,
    "CREATE UNIQUE INDEX concepts_name_key ON concepts (lower(name))",
    "CREATE INDEX concepts_embedding_hnsw ON concepts USING hnsw (embedding vector_cosine_ops)",
    """
    CREATE TABLE concept_aliases (
        old_id uuid PRIMARY KEY,
        new_id uuid NOT NULL REFERENCES concepts (id),
        alias_name text NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT concept_aliases_name_unique UNIQUE (alias_name),
        CONSTRAINT concept_aliases_not_self CHECK (old_id <> new_id)
    )
    """,
    "CREATE INDEX concept_aliases_new_id ON concept_aliases (new_id)",
    f"""
    CREATE TABLE edges (
        id uuid PRIMARY KEY,
        src_id uuid NOT NULL REFERENCES concepts (id),
        dst_id uuid NOT NULL REFERENCES concepts (id),
        type text NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT edges_type CHECK (type IN ({EDGE_TYPES})),
        CONSTRAINT edges_not_self CHECK (src_id <> dst_id),
        CONSTRAINT edges_unique UNIQUE (src_id, dst_id, type)
    )
    """,
    "CREATE INDEX edges_dst_id ON edges (dst_id)",
    """
    CREATE TABLE base_maps (
        id uuid PRIMARY KEY,
        root_concept_id uuid NOT NULL REFERENCES concepts (id),
        prompt_id text NOT NULL,
        model text NOT NULL,
        created_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX base_maps_root ON base_maps (root_concept_id)",
    """
    CREATE TABLE base_map_nodes (
        base_map_id uuid NOT NULL REFERENCES base_maps (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        depth integer NOT NULL,
        position integer NOT NULL,
        PRIMARY KEY (base_map_id, concept_id),
        CONSTRAINT base_map_nodes_depth CHECK (depth >= 0),
        CONSTRAINT base_map_nodes_position CHECK (position >= 0)
    )
    """,
    "GRANT SELECT ON concepts, concept_aliases, edges, base_maps, base_map_nodes TO synapse_app",
    "GRANT SELECT, INSERT ON concepts, concept_aliases, edges, base_maps TO synapse_content",
    "GRANT SELECT, INSERT, DELETE ON base_map_nodes TO synapse_content",
    "GRANT UPDATE (description, embedding, prompt_id, model) ON concepts TO synapse_content",
    "ALTER TABLE instance_settings ADD COLUMN embedding_model text"
    " NOT NULL DEFAULT 'BAAI/bge-small-en-v1.5'",
    "ALTER TABLE instance_settings ADD COLUMN embedding_dim integer NOT NULL DEFAULT 384",
    "INSERT INTO instance_settings (id, updated_at) VALUES (1, now()) ON CONFLICT (id) DO NOTHING",
]

DOWNGRADE = [
    "ALTER TABLE instance_settings DROP COLUMN embedding_dim",
    "ALTER TABLE instance_settings DROP COLUMN embedding_model",
    "DROP TABLE base_map_nodes",
    "DROP TABLE base_maps",
    "DROP TABLE edges",
    "DROP TABLE concept_aliases",
    "DROP TABLE concepts",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
