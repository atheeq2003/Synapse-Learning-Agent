"""Agent runs as jobs: the idempotency key, the budget hold, the lease, cancellation and the end.

`agent_runs` gets what a run needs to run as a job (docs/adr/0013-agent-layer.md): the key that
makes a start retry-safe, the budget hold it reserved and its id, a lease a worker renews while
it runs, the cancel request, and the end (time, cancelled flag, the answer the learner reads).
`agent_steps` is unchanged. The request text is never stored here.

`expired_agent_runs` is the id-and-owner view the scheduler reads to find runs whose lease ran
out. It is granted to `synapse_sched` and nothing else. The app role may update only the new
columns, so a run's row cannot be rewritten by a route. The maintenance role may update the end
columns only, for a memory reset.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    ALTER TABLE agent_runs
        ADD COLUMN idempotency_key text NOT NULL,
        ADD COLUMN reservation_id uuid,
        ADD COLUMN reserved_musd bigint NOT NULL DEFAULT 0,
        ADD COLUMN lease_until timestamptz,
        ADD COLUMN cancel_requested boolean NOT NULL DEFAULT false,
        ADD COLUMN cancelled boolean NOT NULL DEFAULT false,
        ADD COLUMN ended_at timestamptz,
        ADD COLUMN answer text,
        ADD COLUMN steps integer NOT NULL DEFAULT 0,
        ADD CONSTRAINT agent_runs_key UNIQUE (user_id, idempotency_key),
        ADD CONSTRAINT agent_runs_key_shape CHECK (char_length(idempotency_key) BETWEEN 8 AND 64),
        ADD CONSTRAINT agent_runs_reserved CHECK (reserved_musd >= 0),
        ADD CONSTRAINT agent_runs_steps CHECK (steps >= 0),
        ADD CONSTRAINT agent_runs_answer CHECK (answer IS NULL OR char_length(answer) <= 4000),
        ADD CONSTRAINT agent_runs_ended CHECK ((status = 'finished') = (ended_at IS NOT NULL))
    """,
    "CREATE INDEX agent_runs_open_lease ON agent_runs (lease_until)"
    " WHERE status IN ('queued', 'running')",
    """
    CREATE VIEW expired_agent_runs AS
        SELECT id, user_id, lease_until FROM agent_runs
        WHERE status IN ('queued', 'running')
    """,
    "GRANT SELECT ON expired_agent_runs TO synapse_sched",
    """
    GRANT UPDATE (
        route, lease_until, cancel_requested, cancelled, ended_at, answer, steps,
        reservation_id, reserved_musd
    ) ON agent_runs TO synapse_app
    """,
    # A memory reset ends the learner's open runs as the maintenance role (it clears their answers
    # and keeps the rows for the daily cap), so that role may update those columns too.
    """
    GRANT UPDATE (
        status, stop_reason, cancelled, ended_at, lease_until, answer, updated_at
    ) ON agent_runs TO synapse_maint
    """,
]

DOWNGRADE = [
    "DROP VIEW expired_agent_runs",
    "DROP INDEX agent_runs_open_lease",
    """
    ALTER TABLE agent_runs
        DROP CONSTRAINT agent_runs_ended,
        DROP CONSTRAINT agent_runs_answer,
        DROP CONSTRAINT agent_runs_steps,
        DROP CONSTRAINT agent_runs_reserved,
        DROP CONSTRAINT agent_runs_key_shape,
        DROP CONSTRAINT agent_runs_key,
        DROP COLUMN steps,
        DROP COLUMN answer,
        DROP COLUMN ended_at,
        DROP COLUMN cancelled,
        DROP COLUMN cancel_requested,
        DROP COLUMN lease_until,
        DROP COLUMN reserved_musd,
        DROP COLUMN reservation_id,
        DROP COLUMN idempotency_key
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
