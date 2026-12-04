"""Graded answers and answers waiting for a grade.

`check_answers` is one graded answer to a checked question: the learner's choice (MCQ) or words
(free text), the per-key-point grade, the rubric version it was graded against, and the verdict
code derived from it. `pending_grades` keeps a free-text answer whose grading could not run
(provider error, budget, breaker); it writes no evidence, and a sweeper grades it later. Both
tables belong to a user (RLS, owner policy). The sweeper's role reads only the id-only view
`due_pending_grades`.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE check_answers (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        question_id uuid NOT NULL REFERENCES questions (id),
        concept_id uuid NOT NULL REFERENCES concepts (id),
        kind text NOT NULL,
        selected_index integer,
        answer_text text,
        grade jsonb,
        rubric_version text,
        grader_prompt_id text,
        grader_model text,
        passed boolean NOT NULL,
        evidence_seq bigint,
        idempotency_key text NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT check_answers_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT check_answers_kind CHECK (kind IN ('mcq', 'free_text')),
        CONSTRAINT check_answers_shape CHECK (
            (kind = 'mcq' AND selected_index IS NOT NULL AND selected_index >= 0
                 AND answer_text IS NULL AND grade IS NULL AND rubric_version IS NULL)
            OR (kind = 'free_text' AND selected_index IS NULL AND answer_text IS NOT NULL
                 AND grade IS NOT NULL AND rubric_version IS NOT NULL)
        ),
        CONSTRAINT check_answers_text_length CHECK (char_length(answer_text) <= 4000),
        CONSTRAINT check_answers_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE INDEX check_answers_question ON check_answers (user_id, question_id)",
    "ALTER TABLE check_answers ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY check_answers_owner ON check_answers
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON check_answers TO synapse_app",
    """
    CREATE TABLE pending_grades (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        question_id uuid NOT NULL REFERENCES questions (id),
        concept_id uuid NOT NULL REFERENCES concepts (id),
        answer_text text NOT NULL,
        idempotency_key text NOT NULL,
        status text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz NOT NULL,
        error_code text,
        traceparent text,
        request_id text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT pending_grades_key UNIQUE (user_id, idempotency_key),
        CONSTRAINT pending_grades_status CHECK (status IN ('pending', 'graded', 'failed')),
        CONSTRAINT pending_grades_ended CHECK ((status = 'pending') = (ended_at IS NULL)),
        CONSTRAINT pending_grades_failed CHECK (status <> 'failed' OR error_code IS NOT NULL),
        CONSTRAINT pending_grades_text_length CHECK (char_length(answer_text) BETWEEN 1 AND 4000),
        CONSTRAINT pending_grades_key_length CHECK (char_length(idempotency_key) BETWEEN 1 AND 200)
    )
    """,
    "CREATE INDEX pending_grades_due ON pending_grades (next_attempt_at) WHERE status = 'pending'",
    "ALTER TABLE pending_grades ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY pending_grades_owner ON pending_grades
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON pending_grades TO synapse_app",
    "GRANT UPDATE (status, attempts, next_attempt_at, error_code, ended_at)"
    " ON pending_grades TO synapse_app",
    # Ids only: the sweeper finds which user's row is due, then acts as that user. Users with
    # status `deleting` and demo users are skipped here once those columns exist.
    """
    CREATE VIEW due_pending_grades AS
        SELECT id, user_id, next_attempt_at FROM pending_grades WHERE status = 'pending'
    """,
    "GRANT SELECT ON due_pending_grades TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW due_pending_grades",
    "DROP TABLE pending_grades",
    "DROP TABLE check_answers",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
