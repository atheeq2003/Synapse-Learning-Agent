"""Reviews: a scheduled review is an evidence kind, and each review card keeps the time it started.

The evidence log accepts a new kind, `review`: a checked question served again when a card is due.
Its pass or fail moves the mastery score and the card, through `record_evidence`.

`knowledge_states` gains `card_started_at`, the time the card was first made. The five card columns
are set together or not at all. Cards that exist already were made by the rescore of 0028 and have
had no review, so their start is their last review. The rescore of this version is queued again,
so the next `synapse rescore` gives every learner the cards of the new rules (including concepts
Learned since that rescore) and folds the reviews into them.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "'check_answer', 'probe_answer', 'self_report', 'inferred_pass', 'chat_signal', 'memory_edit',"
    " 'downstream_mistake', 'question_retracted', 'explain_back'"
)

UPGRADE = [
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}, 'review'))",
    "ALTER TABLE knowledge_states ADD COLUMN card_started_at timestamptz",
    "UPDATE knowledge_states SET card_started_at = last_review WHERE due_at IS NOT NULL",
    "ALTER TABLE knowledge_states DROP CONSTRAINT knowledge_states_card",
    "ALTER TABLE knowledge_states ADD CONSTRAINT knowledge_states_card CHECK ("
    "num_nulls(stability_days, fsrs_difficulty, due_at, last_review, card_started_at) IN (0, 5)"
    " AND (stability_days IS NULL OR stability_days > 0))",
    "UPDATE rescores SET status = 'queued', users_done = 0, ended_at = NULL WHERE status = 'done'",
]

DOWNGRADE = [
    "DELETE FROM evidence_events WHERE kind = 'review'",
    "ALTER TABLE evidence_events DROP CONSTRAINT evidence_events_kind",
    f"ALTER TABLE evidence_events ADD CONSTRAINT evidence_events_kind"
    f" CHECK (kind IN ({OLD_KINDS}))",
    "ALTER TABLE knowledge_states DROP CONSTRAINT knowledge_states_card",
    "ALTER TABLE knowledge_states DROP COLUMN card_started_at",
    "ALTER TABLE knowledge_states ADD CONSTRAINT knowledge_states_card CHECK ("
    "num_nulls(stability_days, fsrs_difficulty, due_at, last_review) IN (0, 4)"
    " AND (stability_days IS NULL OR stability_days > 0))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
