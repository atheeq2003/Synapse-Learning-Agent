"""The relate callout of a tutor reply: the familiar concept it builds on and the message it was
learned in.

Both columns are set once, in the same short transaction that writes the assistant message. The
callout is read with the message, so it survives a reload. A learner who calls it not helpful is
recorded as a rating (`episodic_entries`), not here.

When the learned message goes, its id is set to NULL and the concept id stays: the reply keeps its
text, and a callout without its message is never shown or rated. A message id never exists without
its concept.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    ALTER TABLE messages
        ADD COLUMN relate_concept_id uuid REFERENCES concepts (id),
        ADD COLUMN relate_message_id uuid REFERENCES messages (id) ON DELETE SET NULL,
        ADD CONSTRAINT messages_relate_link CHECK (
            (relate_concept_id IS NULL OR role = 'assistant')
            AND (relate_message_id IS NULL OR relate_concept_id IS NOT NULL)
        )
    """,
    "GRANT UPDATE (relate_concept_id, relate_message_id) ON messages TO synapse_app",
]

DOWNGRADE = [
    "ALTER TABLE messages DROP CONSTRAINT messages_relate_link",
    "ALTER TABLE messages DROP COLUMN relate_message_id",
    "ALTER TABLE messages DROP COLUMN relate_concept_id",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
