"""What the audit log records. Pure: names and shapes only."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID


class EventType(StrEnum):
    SIGN_IN = "sign_in"
    SESSION_CREATED = "session_created"
    SESSION_REVOKED = "session_revoked"
    PASSWORD_CHANGED = "password_changed"  # noqa: S105 (an event name, not a password)
    EMAIL_CHANGED = "email_changed"
    OAUTH_LINKED = "oauth_linked"
    BREAKER_LIMIT_SET = "breaker_limit_set"  # an operator action
    ACCOUNT_DELETION_REQUESTED = "account_deletion_requested"
    ACCOUNT_DELETED = "account_deleted"  # written by the deletion job, with no actor
    MEMORY_BULK_EDIT = "memory_bulk_edit"  # several memory notes deleted in one request
    EXPORT_REQUESTED = "export_requested"  # a learner asked for an archive of their memory
    EXPORT_DOWNLOADED = "export_downloaded"  # a learner opened an archive's download link
    MEMORY_RESET = "memory_reset"  # a learner's memory was wiped (written by the reset job)
    BYO_KEY_SAVED = "byo_key_saved"  # a learner saved their own provider key (no key in the row)
    BYO_KEY_FIRST_USED = "byo_key_first_used"  # the first call that used that key
    BYO_KEY_DELETED = "byo_key_deleted"
    QUESTION_RETRACTED = "question_retracted"  # an operator action
    PASSWORD_RESET_BY_OPERATOR = "password_reset_by_operator"  # noqa: S105 (an event name)
    ROLES_BOOTSTRAPPED = "roles_bootstrapped"  # an operator action (the database roles)
    BASEMAP_REBUILT = "basemap_rebuilt"  # an operator action (a cached base map was dropped)
    CONCEPTS_MERGED = "concepts_merged"  # an operator action (an alias was written)
    EMBEDDINGS_REEMBEDDED = "embeddings_reembedded"  # an operator action (every concept)
    RESCORE_RUN = "rescore_run"  # an operator action (a rescore finished or failed)


class Result(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class Actor:
    """Who did it: a known user, anonymous (an attempt that names no account), or the operator
    (a `synapse` CLI command, no user)."""

    kind: Literal["user", "anonymous", "operator"]
    user_id: UUID | None = None

    def __post_init__(self) -> None:
        if (self.kind == "user") != (self.user_id is not None):
            raise ValueError("a user actor has an id and an anonymous actor has none")

    @classmethod
    def user(cls, user_id: UUID) -> "Actor":
        return cls("user", user_id)

    @classmethod
    def anonymous(cls) -> "Actor":
        return cls("anonymous")

    @classmethod
    def operator(cls) -> "Actor":
        return cls("operator")
