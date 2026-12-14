"""The agent layer's tables: runs, their steps and study plans (docs/adr/0013-agent-layer.md).

`agent_runs` is one agent run: its route, status, stop reason and what it cost. `agent_steps` is one
model call inside a run: the specialist, the tool name, digests of the arguments and the result,
counts, tokens and cost. It never holds learner text or tool output. `study_plans` is a plan that a
planner run proposed and the code checked and stored.

Each table has `user_id NOT NULL` with row-level security. A step or a plan points at its run with
`(run_id, user_id)`, so a row can only name a run of the same learner. The app role reads and writes
its own rows (steps are only appended); the maintenance role reads and deletes them for account
deletion, memory reset and export.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STOP_REASONS = (
    "'done', 'max_steps', 'budget', 'deadline', 'repeat', 'refused', 'breaker_open',"
    " 'unroutable', 'error'"
)

UPGRADE = [
    f"""
    CREATE TABLE agent_runs (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        route text NOT NULL,
        status text NOT NULL,
        stop_reason text,
        cost_micro_usd bigint NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT agent_runs_owner UNIQUE (id, user_id),
        CONSTRAINT agent_runs_route CHECK (char_length(route) BETWEEN 1 AND 64),
        CONSTRAINT agent_runs_status CHECK (status IN ('queued', 'running', 'finished')),
        CONSTRAINT agent_runs_stop CHECK ((status = 'finished') = (stop_reason IS NOT NULL)),
        CONSTRAINT agent_runs_stop_reason
            CHECK (stop_reason IS NULL OR stop_reason IN ({STOP_REASONS})),
        CONSTRAINT agent_runs_cost CHECK (cost_micro_usd >= 0)
    )
    """,
    "CREATE INDEX agent_runs_user_day ON agent_runs (user_id, created_at)",
    """
    CREATE TABLE agent_steps (
        id uuid PRIMARY KEY,
        run_id uuid NOT NULL,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        step_no integer NOT NULL,
        specialist text NOT NULL,
        tool_name text,
        argument_digest text,
        result_digest text,
        result_chars integer NOT NULL DEFAULT 0,
        input_tokens integer NOT NULL DEFAULT 0,
        output_tokens integer NOT NULL DEFAULT 0,
        cost_micro_usd bigint NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL,
        CONSTRAINT agent_steps_run FOREIGN KEY (run_id, user_id)
            REFERENCES agent_runs (id, user_id) ON DELETE CASCADE,
        CONSTRAINT agent_steps_key UNIQUE (run_id, step_no),
        CONSTRAINT agent_steps_no CHECK (step_no > 0),
        CONSTRAINT agent_steps_specialist CHECK (specialist IN ('map', 'tutor', 'planner')),
        CONSTRAINT agent_steps_tool CHECK (
            tool_name IS NULL OR char_length(tool_name) BETWEEN 1 AND 64),
        CONSTRAINT agent_steps_digests CHECK (
            (argument_digest IS NULL OR char_length(argument_digest) = 64)
            AND (result_digest IS NULL OR char_length(result_digest) = 64)),
        CONSTRAINT agent_steps_counts CHECK (
            result_chars >= 0 AND input_tokens >= 0 AND output_tokens >= 0
            AND cost_micro_usd >= 0)
    )
    """,
    """
    CREATE TABLE study_plans (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        run_id uuid,
        goal text NOT NULL,
        due_on date,
        plan jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at timestamptz NOT NULL,
        CONSTRAINT study_plans_run FOREIGN KEY (run_id, user_id)
            REFERENCES agent_runs (id, user_id),
        CONSTRAINT study_plans_goal CHECK (char_length(goal) BETWEEN 1 AND 500),
        CONSTRAINT study_plans_shape CHECK (jsonb_typeof(plan) = 'object')
    )
    """,
    "ALTER TABLE agent_runs ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE agent_steps ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE study_plans ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY agent_runs_owner ON agent_runs
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    """
    CREATE POLICY agent_steps_owner ON agent_steps
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    """
    CREATE POLICY study_plans_owner ON study_plans
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON agent_runs TO synapse_app",
    "GRANT UPDATE (status, stop_reason, cost_micro_usd, updated_at) ON agent_runs TO synapse_app",
    "GRANT SELECT, INSERT ON agent_steps TO synapse_app",
    "GRANT SELECT, INSERT ON study_plans TO synapse_app",
    "GRANT SELECT, DELETE ON agent_runs TO synapse_maint",
    "GRANT SELECT, DELETE ON agent_steps TO synapse_maint",
    "GRANT SELECT, DELETE ON study_plans TO synapse_maint",
]

DOWNGRADE = [
    "DROP TABLE study_plans",
    "DROP TABLE agent_steps",
    "DROP TABLE agent_runs",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
