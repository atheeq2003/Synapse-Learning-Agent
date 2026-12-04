"""Question bank: the questions learners are checked with, and the jobs that fill the bank.

`questions` holds shared rows (`owner_user_id IS NULL`, written only by the content role) and,
later, a learner's own rows. The app role reads the shared rows and its own; nothing the app role
does can write a question. A question is `draft` until checked; only `checked` ones are served,
and a multiple-choice key that fails its check is `rejected`.

`question_fills` is the job row behind a fill, shaped like `map_builds`: one running fill per
concept, a lease, an idempotency key. The app role may create one (serving a question when stock
is low); only the content role changes it. The id-only `pending_jobs` view lists both kinds.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE question_fills (
        id uuid PRIMARY KEY,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        status text NOT NULL,
        idempotency_key text NOT NULL,
        lease_until timestamptz NOT NULL,
        lease_token uuid,
        traceparent text,
        request_id text,
        error_code text,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT question_fills_status CHECK (status IN ('running', 'done', 'failed')),
        CONSTRAINT question_fills_idempotency UNIQUE (idempotency_key),
        CONSTRAINT question_fills_failed CHECK ((status = 'failed') = (error_code IS NOT NULL)),
        CONSTRAINT question_fills_ended CHECK ((status = 'running') = (ended_at IS NULL))
    )
    """,
    "CREATE UNIQUE INDEX question_fills_one_running ON question_fills (concept_id)"
    " WHERE status = 'running'",
    "CREATE INDEX question_fills_concept ON question_fills (concept_id, created_at)",
    "GRANT SELECT, INSERT ON question_fills TO synapse_app",
    "GRANT SELECT, INSERT ON question_fills TO synapse_content",
    "GRANT UPDATE (status, lease_until, lease_token, error_code, ended_at)"
    " ON question_fills TO synapse_content",
    """
    CREATE TABLE questions (
        id uuid PRIMARY KEY,
        concept_id uuid NOT NULL REFERENCES concepts (id),
        owner_user_id uuid REFERENCES users (id) ON DELETE CASCADE,
        fill_id uuid REFERENCES question_fills (id),
        status text NOT NULL,
        level text NOT NULL,
        kind text NOT NULL,
        stem text NOT NULL,
        options jsonb,
        answer_index integer,
        rubric jsonb NOT NULL,
        key_point_ids text[] NOT NULL,
        prompt_id text NOT NULL,
        model text NOT NULL,
        check_prompt_id text,
        check_model text,
        created_at timestamptz NOT NULL,
        checked_at timestamptz,
        CONSTRAINT questions_status CHECK (status IN ('draft', 'checked', 'rejected')),
        CONSTRAINT questions_level CHECK (level IN ('recall', 'apply', 'transfer')),
        CONSTRAINT questions_kind CHECK (kind IN ('mcq', 'free_text')),
        CONSTRAINT questions_stem_length CHECK (char_length(stem) BETWEEN 1 AND 1000),
        CONSTRAINT questions_key_points CHECK (cardinality(key_point_ids) >= 1),
        CONSTRAINT questions_mcq_shape CHECK (
            (kind = 'mcq' AND options IS NOT NULL AND answer_index IS NOT NULL
                 AND answer_index >= 0 AND jsonb_array_length(options) >= 2
                 AND answer_index < jsonb_array_length(options))
            OR (kind = 'free_text' AND options IS NULL AND answer_index IS NULL)
        ),
        CONSTRAINT questions_checked_at CHECK ((status = 'draft') = (checked_at IS NULL))
    )
    """,
    "CREATE INDEX questions_concept ON questions (concept_id, status)",
    "CREATE INDEX questions_fill ON questions (fill_id)",
    "ALTER TABLE questions ENABLE ROW LEVEL SECURITY",
    # A learner's own rows (none are written yet).
    """
    CREATE POLICY questions_owner ON questions TO synapse_app
        USING (owner_user_id = app_current_user_id())
        WITH CHECK (owner_user_id = app_current_user_id())
    """,
    # Shared rows: everyone reads them, the app role writes none.
    """
    CREATE POLICY questions_shared_read ON questions FOR SELECT TO synapse_app
        USING (owner_user_id IS NULL)
    """,
    # The content role writes shared rows only.
    """
    CREATE POLICY questions_shared_write ON questions TO synapse_content
        USING (owner_user_id IS NULL)
        WITH CHECK (owner_user_id IS NULL)
    """,
    "GRANT SELECT ON questions TO synapse_app",
    "GRANT SELECT, INSERT ON questions TO synapse_content",
    "GRANT UPDATE (status, check_prompt_id, check_model, checked_at) ON questions"
    " TO synapse_content",
    """
    CREATE OR REPLACE VIEW pending_jobs AS
        SELECT 'map_build'::text AS kind, id, lease_until FROM map_builds WHERE status = 'running'
        UNION ALL
        SELECT 'question_fill'::text AS kind, id, lease_until FROM question_fills
        WHERE status = 'running'
    """,
]

DOWNGRADE = [
    """
    CREATE OR REPLACE VIEW pending_jobs AS
        SELECT 'map_build'::text AS kind, id, lease_until FROM map_builds WHERE status = 'running'
    """,
    "DROP TABLE questions",
    "DROP TABLE question_fills",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
