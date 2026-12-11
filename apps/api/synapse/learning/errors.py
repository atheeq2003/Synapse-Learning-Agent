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


class ExplainBackUnavailableError(DomainError):
    """The concept has no key points to check an explanation against yet (no checked free-text
    question with a rubric)."""

    code = "explain_back_unavailable"
    detail = "There is nothing to check an explanation against for this concept yet."


class ReviewNotDueError(DomainError):
    """The concept has no review due now (it is not scheduled, or it was reviewed already)."""

    code = "review_not_due"
    detail = "This concept is not due for review."


class GraderUnavailableError(DomainError):
    """The grader could not run or returned something that does not fit the rubric. Nothing was
    recorded; the learner can try again."""

    code = "grader_unavailable"
    detail = "Grading is not available right now. Nothing was recorded. Try again in a moment."


class ReminderSettingsError(DomainError):
    """A reminder setting does not fit: the time zone is not one the runtime knows."""

    code = "reminder_settings_invalid"
    detail = "The reminder settings are not valid."


class ReminderLinkError(DomainError):
    """The unsubscribe link is not one this instance made, or its learner is gone."""

    code = "reminder_link_invalid"
    detail = "This link is not valid."
