"""The demo seed's grants for the maintenance role.

`synapse seed-demo` rebuilds the demo learner's history in one maintenance transaction:
the shared graph rows of its maps, the learner's topics, threads and messages, their session and
access-log rows, and the lookup of the demo account's id. The maintenance role could not write any
of these. The grants are the inserts and updates the seed makes, and nothing that reads another
learner's rows: the row-level security policies still scope every user table to the one account.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    # The seed checks the demo account is active before each learner write (`require_active` takes
    # a row lock, which PostgreSQL grants only with UPDATE). The seed never changes a user's row.
    "GRANT UPDATE (status) ON users TO synapse_maint",
    "GRANT INSERT ON concepts TO synapse_maint",
    "GRANT INSERT ON base_maps, base_map_nodes TO synapse_maint",
    "GRANT SELECT, INSERT ON user_topics TO synapse_maint",
    "GRANT SELECT, INSERT ON tutor_threads, messages TO synapse_maint",
    # A thread is locked and touched by the write that adds to it (its row lock needs UPDATE).
    "GRANT UPDATE (updated_at, last_traceparent, last_request_id)"
    " ON tutor_threads TO synapse_maint",
    "GRANT UPDATE (relate_concept_id, relate_message_id) ON messages TO synapse_maint",
    "GRANT SELECT, INSERT, DELETE ON sessions TO synapse_maint",
    "GRANT EXECUTE ON FUNCTION auth_demo_user_id() TO synapse_maint",
    # The seed empties the demo account's access log before it writes the fixture's sign-ins. The
    # expired-only delete policy (0038) would keep those rows and every rebuild would add copies, so
    # this policy lets the seed delete the demo account's own rows and no other account's.
    "CREATE POLICY audit_events_maint_demo_delete ON audit_events FOR DELETE TO synapse_maint"
    " USING (actor_user_id = auth_demo_user_id())",
]

DOWNGRADE = [
    "DROP POLICY audit_events_maint_demo_delete ON audit_events",
    "REVOKE EXECUTE ON FUNCTION auth_demo_user_id() FROM synapse_maint",
    "REVOKE SELECT, INSERT, DELETE ON sessions FROM synapse_maint",
    "REVOKE UPDATE (relate_concept_id, relate_message_id) ON messages FROM synapse_maint",
    "REVOKE UPDATE (updated_at, last_traceparent, last_request_id) ON tutor_threads"
    " FROM synapse_maint",
    "REVOKE SELECT, INSERT ON tutor_threads, messages FROM synapse_maint",
    "REVOKE SELECT, INSERT ON user_topics FROM synapse_maint",
    "REVOKE INSERT ON base_maps, base_map_nodes FROM synapse_maint",
    "REVOKE INSERT ON concepts FROM synapse_maint",
    "REVOKE UPDATE (status) ON users FROM synapse_maint",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
