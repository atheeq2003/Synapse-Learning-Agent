"""Errors of grading. Fixed words only: never an answer, a stem or a model output."""

from synapse.errors import DomainError


class InvalidAnswerError(DomainError):
    """The answer does not fit the question: wrong kind, or an option that does not exist."""

    code = "invalid_answer"
    detail = "That answer does not fit this question."
