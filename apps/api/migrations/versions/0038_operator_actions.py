"""Operator actions go through the maintenance role and are audited; audit rows expire after a year.

Every `synapse` command that changes shared or instance state now runs in a maintenance-role
transaction (`MaintDatabase.system_tx`) and writes one audit entry with the operator as actor. The
event types for the new commands are added to the constraint here. The maintenance role may insert
an operator entry only (no user is named), so a command cannot write a learner's entry.

The nightly retention job is the only path that deletes audit rows. The maintenance role may see
and delete an entry only once it is older than one year, so a bug in the job cannot reach a recent
entry. The app role still has no UPDATE or DELETE on `audit_events`.

The grants cover what the commands need and nothing more: the base map rebuild deletes a cached
base map and the concepts nothing else references; the merge writes an alias, redirects edges and
re-points a cached base map's build row; re-embedding updates each concept's vector and the
instance's embedding record; the breaker command writes the instance's limit.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The event types as 0036 left them (the constraint before this revision).
AUDIT_TYPES_BEFORE = (
    "'sign_in', 'session_created', 'session_revoked', 'password_changed', 'email_changed',"
    " 'oauth_linked', 'breaker_limit_set', 'account_deletion_requested', 'account_deleted',"
    " 'memory_bulk_edit', 'export_requested', 'export_downloaded', 'memory_reset',"
    " 'byo_key_saved', 'byo_key_first_used', 'byo_key_deleted', 'question_retracted',"
    " 'password_reset_by_operator'"
)
NEW_TYPES = (
    "'roles_bootstrapped', 'basemap_rebuilt', 'concepts_merged', 'embeddings_reembedded',"
    " 'rescore_run'"
)
EXPIRED = "occurred_at < now() - interval '365 days'"

UPGRADE = [
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}, {NEW_TYPES}))",
    "GRANT DELETE ON audit_events TO synapse_maint",
    """
    CREATE POLICY audit_events_maint_operator ON audit_events FOR INSERT TO synapse_maint
        WITH CHECK (actor_kind = 'operator' AND actor_user_id IS NULL)
    """,
    f"""
    CREATE POLICY audit_events_maint_expired_read ON audit_events FOR SELECT TO synapse_maint
        USING ({EXPIRED})
    """,
    f"""
    CREATE POLICY audit_events_maint_expired_delete ON audit_events FOR DELETE TO synapse_maint
        USING ({EXPIRED})
    """,
    # Instance settings: the breaker limit (set-limit) and the embedding record (reembed).
    "GRANT SELECT, INSERT ON instance_settings TO synapse_maint",
    "GRANT UPDATE (breaker_limit_musd, updated_at, embedding_model, embedding_dim)"
    " ON instance_settings TO synapse_maint",
    # Shared graph: merge and base map rebuild.
    "GRANT SELECT, DELETE ON concepts TO synapse_maint",
    "GRANT UPDATE (embedding) ON concepts TO synapse_maint",
    "GRANT INSERT ON concept_aliases TO synapse_maint",
    "GRANT SELECT, INSERT, DELETE ON edges TO synapse_maint",
    "GRANT SELECT, DELETE ON base_maps TO synapse_maint",
    "GRANT SELECT, DELETE ON base_map_nodes TO synapse_maint",
    "GRANT SELECT, UPDATE (base_map_id) ON map_builds TO synapse_maint",
]

DOWNGRADE = [
    "REVOKE SELECT, UPDATE (base_map_id) ON map_builds FROM synapse_maint",
    "REVOKE SELECT, DELETE ON base_map_nodes FROM synapse_maint",
    "REVOKE SELECT, DELETE ON base_maps FROM synapse_maint",
    "REVOKE SELECT, INSERT, DELETE ON edges FROM synapse_maint",
    "REVOKE INSERT ON concept_aliases FROM synapse_maint",
    "REVOKE UPDATE (embedding) ON concepts FROM synapse_maint",
    "REVOKE SELECT, DELETE ON concepts FROM synapse_maint",
    "REVOKE UPDATE (breaker_limit_musd, updated_at, embedding_model, embedding_dim)"
    " ON instance_settings FROM synapse_maint",
    "REVOKE SELECT, INSERT ON instance_settings FROM synapse_maint",
    "DROP POLICY audit_events_maint_expired_delete ON audit_events",
    "DROP POLICY audit_events_maint_expired_read ON audit_events",
    "DROP POLICY audit_events_maint_operator ON audit_events",
    "REVOKE DELETE ON audit_events FROM synapse_maint",
    "DELETE FROM audit_events WHERE event_type IN"
    " ('roles_bootstrapped', 'basemap_rebuilt', 'concepts_merged', 'embeddings_reembedded',"
    " 'rescore_run')",
    "ALTER TABLE audit_events DROP CONSTRAINT audit_events_type",
    "ALTER TABLE audit_events ADD CONSTRAINT audit_events_type CHECK (event_type IN"
    f" ({AUDIT_TYPES_BEFORE}))",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
