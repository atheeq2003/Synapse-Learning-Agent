"""Errors of grading. Fixed words only: never an answer, a stem or a model output."""

from synapse.errors import DomainError


class InvalidAnswerError(DomainError):
    """The answer does not fit the question: wrong kind, or an option that does not exist."""

    code = "invalid_answer"
    detail = "That answer does not fit this question."


class ProbeNotReadyError(DomainError):
    """Fewer than 3 concepts on the path have checked questions yet."""

    code = "probe_not_ready"
    detail = "The check is not ready yet. Try again in a moment."


class QuickCheckClosedError(DomainError):
    """The quick check has ended (skipped or finished): its questions take no more answers."""

    code = "quick_check_closed"
    detail = "This check has ended. Start a new one to answer more questions."
