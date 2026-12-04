"""Errors of the tutor. Fixed words only: never a message, a concept name or a model output."""

from synapse.errors import DomainError


class StreamInProgressError(DomainError):
    """The thread's last reply is still streaming; wait for `msg.done` before sending."""

    code = "stream_in_progress"
    detail = "The tutor is still answering. Wait for it to finish, then send your message."


class RetryNotPossibleError(DomainError):
    """Only the thread's newest reply can be retried, and only when it failed."""

    code = "retry_not_possible"
    detail = "That reply cannot be retried."
