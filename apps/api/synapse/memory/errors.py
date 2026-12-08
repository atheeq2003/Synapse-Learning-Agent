"""Memory errors. The first four (account deletion, memory reset) are retried by their jobs; they
never reach a client."""

from synapse.errors import DomainError


class DeletionWaitError(Exception):
    """The user still has a running job: try again after its lease ends."""


class TracesRemainError(Exception):
    """Langfuse still lists traces of the user after the delete: try again later."""


class ResetWaitError(Exception):
    """A memory reset found a tutor reply still streaming: try again after it ends."""


class ResetWrittenError(Exception):
    """Rows came back while a memory reset deleted them: the attempt is rolled back and retried."""


class DeletionNotConfirmedError(DomainError):
    code = "deletion_not_confirmed"
    detail = "Type delete to confirm."


class KeyInUseError(DomainError):
    code = "idempotency_key_in_use"
    detail = "That idempotency key was already used for another request."


class InvalidCursorError(DomainError):
    code = "invalid_cursor"
    detail = "The page cursor is not valid. Start again from the first page."


class ExportNotReadyError(DomainError):
    code = "export_not_ready"
    detail = "The export is not ready yet."


class ExportExpiredError(DomainError):
    code = "export_expired"
    detail = "This export has expired. Request a new one."
