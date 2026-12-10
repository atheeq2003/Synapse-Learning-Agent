"""Quick checks: a one-minute set of checked questions on one concept.

A quick check belongs to one user and one concept. `quick_check_items` holds its 3 to 5 questions in
order and, once each is graded, whether it passed. The answers are the ordinary `check_answers` rows
and their evidence comes from `record_evidence`. `start_state` is the concept's state when the check
began, so the summary can say whether the state changed.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE quick_checks (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        status text NOT NULL,
        start_state text NOT NULL,
        idempotency_key text NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT quick_checks_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT quick_checks_status
            CHECK (status IN ('preparing', 'active', 'done', 'dropped')),
        CONSTRAINT quick_checks_start_state
            CHECK (start_state IN ('unknown', 'learning', 'fading', 'learned')),
        CONSTRAINT quick_checks_ended
            CHECK ((status IN ('done', 'dropped')) = (ended_at IS NOT NULL)),
        CONSTRAINT quick_checks_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE UNIQUE INDEX quick_checks_open ON quick_checks (user_id, concept_id)"
    " WHERE status IN ('preparing', 'active')",
    "CREATE INDEX quick_checks_concept ON quick_checks (user_id, concept_id, created_at)",
    """
    CREATE TABLE quick_check_items (
        check_id uuid NOT NULL REFERENCES quick_checks (id) ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        position integer NOT NULL,
        question_id uuid NOT NULL REFERENCES questions (id),
        passed boolean,
        PRIMARY KEY (check_id, position),
        CONSTRAINT quick_check_items_question UNIQUE (check_id, question_id),
        CONSTRAINT quick_check_items_position CHECK (position BETWEEN 1 AND 5)
    )
    """,
    "CREATE INDEX quick_check_items_user ON quick_check_items (user_id)",
    "ALTER TABLE quick_checks ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY quick_checks_owner ON quick_checks
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "ALTER TABLE quick_check_items ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY quick_check_items_owner ON quick_check_items
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON quick_checks TO synapse_app",
    "GRANT UPDATE (status, updated_at, ended_at) ON quick_checks TO synapse_app",
    "GRANT SELECT, INSERT ON quick_check_items TO synapse_app",
    "GRANT UPDATE (passed) ON quick_check_items TO synapse_app",
    # Account deletion and memory reset remove a learner's rows as the maintenance role.
    "GRANT SELECT, DELETE ON quick_checks TO synapse_maint",
    "GRANT SELECT, DELETE ON quick_check_items TO synapse_maint",
]

DOWNGRADE = [
    "DROP TABLE quick_check_items",
    "DROP TABLE quick_checks",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
