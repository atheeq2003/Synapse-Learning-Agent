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


class MessageNotFinishedError(DomainError):
    """Only a finished tutor reply can be rated."""

    code = "message_not_finished"
    detail = "That reply is not finished yet."


class QuestionNotCheckedError(DomainError):
    """A reply can ask only a checked multiple-choice question of its own concept."""

    code = "question_not_checked"
    detail = "That question is not a checked question of this concept."


class UnknownBlockError(DomainError):
    """The message holds no analogy with that id."""

    code = "unknown_block"
    detail = "That message has no analogy with that id."
