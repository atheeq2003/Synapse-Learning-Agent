"""Topics users typed: `user_topics`, and the policy version on base maps.

`user_topics` is private (owner policy). A row exists only for a topic the content policy let
through; a refused topic leaves nothing. `concept_id` is empty while the user still has to pick
one of the named senses (`senses`: model content, not user text). `base_maps.policy_version`
records the content policy in force when a shared map was made (AD-26).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE user_topics (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        raw_text text NOT NULL,
        concept_id uuid REFERENCES concepts (id),
        status text NOT NULL,
        senses jsonb,
        policy_version text NOT NULL,
        prompt_id text NOT NULL,
        model text NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT user_topics_status CHECK (status IN ('needs_sense', 'resolved')),
        CONSTRAINT user_topics_text CHECK (char_length(raw_text) BETWEEN 1 AND 200),
        CONSTRAINT user_topics_resolved CHECK (
            (status = 'resolved') = (concept_id IS NOT NULL)
        ),
        CONSTRAINT user_topics_senses CHECK ((status = 'needs_sense') = (senses IS NOT NULL))
    )
    """,
    "CREATE INDEX user_topics_user ON user_topics (user_id, created_at)",
    "ALTER TABLE user_topics ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY user_topics_owner ON user_topics
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON user_topics TO synapse_app",
    "GRANT UPDATE (concept_id, status, senses) ON user_topics TO synapse_app",
    "ALTER TABLE base_maps ADD COLUMN policy_version text NOT NULL",
]

DOWNGRADE = [
    "ALTER TABLE base_maps DROP COLUMN policy_version",
    "DROP TABLE user_topics",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
