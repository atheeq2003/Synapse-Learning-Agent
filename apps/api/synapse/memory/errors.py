"""Account-deletion errors. The first two are retried by the job; they never reach a client."""

from synapse.errors import DomainError


class DeletionWaitError(Exception):
    """The user still has a running job: try again after its lease ends."""


class TracesRemainError(Exception):
    """Langfuse still lists traces of the user after the delete: try again later."""


class DeletionNotConfirmedError(DomainError):
    code = "deletion_not_confirmed"
    detail = "Type delete to confirm."
