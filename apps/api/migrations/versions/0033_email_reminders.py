"""Email reminders: learner settings on `users`, one send row per learner and local day, and the
id-only `due_reminders` view for the hourly sweep.

`users` gains the reminder settings: the IANA zone the local day is taken in, the local hour a
reminder may go out (from 0 to 23), and whether reminders are on at all. The app role may set only
those three and the update time (the unsubscribe link sets `reminders_on` from its signed token).

`reminder_sends` is the job row: one per learner and local date, unique on (user, local date), so
a retried sweep or a time-zone change cannot make a second row for the same day. Its status is
`queued` until the send settles it to `sent` or `failed`; a `queued` or settled row is never sent
again. The maintenance role removes these rows with the account.

`due_reminders` is the scheduler's view: the ids of learners who may be reminded (active, not the
demo, address confirmed, reminders on) and who have a review due now. It holds ids only.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE users ADD COLUMN timezone text NOT NULL DEFAULT 'UTC'",
    "ALTER TABLE users ADD COLUMN reminder_hour smallint NOT NULL DEFAULT 8",
    "ALTER TABLE users ADD CONSTRAINT users_reminder_hour CHECK (reminder_hour BETWEEN 0 AND 23)",
    "ALTER TABLE users ADD COLUMN reminders_on boolean NOT NULL DEFAULT true",
    "GRANT UPDATE (timezone, reminder_hour, reminders_on) ON users TO synapse_app",
    """
    CREATE TABLE reminder_sends (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        local_date date NOT NULL,
        status text NOT NULL,
        due_count integer NOT NULL,
        created_at timestamptz NOT NULL,
        ended_at timestamptz,
        CONSTRAINT reminder_sends_once UNIQUE (user_id, local_date),
        CONSTRAINT reminder_sends_status CHECK (status IN ('queued', 'sent', 'failed')),
        CONSTRAINT reminder_sends_ended CHECK ((status = 'queued') = (ended_at IS NULL)),
        CONSTRAINT reminder_sends_due CHECK (due_count > 0)
    )
    """,
    "CREATE INDEX reminder_sends_user_created ON reminder_sends (user_id, created_at)",
    "ALTER TABLE reminder_sends ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY reminder_sends_owner ON reminder_sends
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON reminder_sends TO synapse_app",
    "GRANT UPDATE (status, ended_at) ON reminder_sends TO synapse_app",
    "GRANT SELECT, DELETE ON reminder_sends TO synapse_maint",
    """
    CREATE VIEW due_reminders AS
        SELECT u.id AS user_id
        FROM users u
        WHERE u.status = 'active'
          AND NOT u.is_demo
          AND u.email_confirmed_at IS NOT NULL
          AND u.reminders_on
          AND EXISTS (
              SELECT 1 FROM knowledge_states k
              WHERE k.user_id = u.id AND k.due_at IS NOT NULL AND k.due_at <= now())
    """,
    "GRANT SELECT ON due_reminders TO synapse_sched",
]

DOWNGRADE = [
    "DROP VIEW due_reminders",
    "DROP TABLE reminder_sends",
    "ALTER TABLE users DROP COLUMN reminders_on",
    "ALTER TABLE users DROP COLUMN reminder_hour",
    "ALTER TABLE users DROP COLUMN timezone",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
