"""Budget: one account per user plus one for the instance, and the ledger of what it spent.

`budget_accounts` holds the counters for the current month (settled and reserved micro-USD),
locked with `SELECT ... FOR UPDATE` while a reservation is made. `budget_ledger` is append-only:
a `reserve` row, closed by one `settle` or one `release` row that points back at it. The
instance account is the row whose `user_id` is the nil UUID. Row-level security shows a user
only their own rows; the app role cannot delete either table.

`budget_expired_reservations` (SECURITY DEFINER, owned by the migrate role) lists open
reservations past their expiry, as (user id, reservation id) pairs, so the sweeper can release
each one under that user's own transaction.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE budget_accounts (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL,
        kind text NOT NULL,
        plan text NOT NULL,
        period date NOT NULL,
        settled_musd bigint NOT NULL DEFAULT 0,
        reserved_musd bigint NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT budget_accounts_user_key UNIQUE (user_id),
        CONSTRAINT budget_accounts_kind CHECK (kind IN ('user', 'instance')),
        CONSTRAINT budget_accounts_settled CHECK (settled_musd >= 0),
        CONSTRAINT budget_accounts_reserved CHECK (reserved_musd >= 0),
        CONSTRAINT budget_accounts_period CHECK (extract(day FROM period) = 1)
    )
    """,
    "ALTER TABLE budget_accounts ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY budget_accounts_owner ON budget_accounts
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON budget_accounts TO synapse_app",
    """
    GRANT UPDATE (period, settled_musd, reserved_musd, updated_at)
        ON budget_accounts TO synapse_app
    """,
    """
    CREATE TABLE budget_ledger (
        id uuid PRIMARY KEY,
        account_id uuid NOT NULL REFERENCES budget_accounts (id) ON DELETE CASCADE,
        user_id uuid NOT NULL,
        kind text NOT NULL,
        amount_musd bigint NOT NULL,
        reservation_id uuid REFERENCES budget_ledger (id),
        expires_at timestamptz,
        created_at timestamptz NOT NULL,
        CONSTRAINT budget_ledger_kind CHECK (kind IN ('reserve', 'settle', 'release')),
        CONSTRAINT budget_ledger_amount CHECK (amount_musd >= 0),
        CONSTRAINT budget_ledger_closes CHECK ((kind = 'reserve') = (reservation_id IS NULL)),
        CONSTRAINT budget_ledger_expiry CHECK ((kind = 'reserve') = (expires_at IS NOT NULL)),
        CONSTRAINT budget_ledger_close_once UNIQUE (reservation_id, kind)
    )
    """,
    "CREATE INDEX budget_ledger_account ON budget_ledger (account_id, created_at)",
    "CREATE INDEX budget_ledger_open ON budget_ledger (expires_at) WHERE kind = 'reserve'",
    "ALTER TABLE budget_ledger ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY budget_ledger_owner ON budget_ledger
        USING (user_id = app_current_user_id())
        WITH CHECK (user_id = app_current_user_id())
    """,
    "GRANT SELECT, INSERT ON budget_ledger TO synapse_app",
    """
    CREATE FUNCTION budget_expired_reservations(due timestamptz, max_rows integer)
    RETURNS TABLE (user_id uuid, reservation_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$
        SELECT r.user_id, r.id FROM public.budget_ledger r
        WHERE r.kind = 'reserve' AND r.expires_at <= due
          AND NOT EXISTS (
              SELECT 1 FROM public.budget_ledger c
              WHERE c.reservation_id = r.id AND c.kind IN ('settle', 'release')
          )
        ORDER BY r.expires_at
        LIMIT max_rows
    $$
    """,
    "REVOKE ALL ON FUNCTION budget_expired_reservations(timestamptz, integer) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION budget_expired_reservations(timestamptz, integer) TO synapse_app",
]

DOWNGRADE = [
    "DROP FUNCTION budget_expired_reservations(timestamptz, integer)",
    "DROP TABLE budget_ledger",
    "DROP TABLE budget_accounts",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
