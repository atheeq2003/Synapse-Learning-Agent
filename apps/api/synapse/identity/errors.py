"""Identity errors. Mapped to HTTP statuses in `synapse.http.problems`."""

from synapse.errors import DomainError


class TokenInvalidError(DomainError):
    """Unknown token, or one made for another purpose."""

    code = "token_invalid"
    detail = "This link is not valid. Ask for a new one."


class TokenExpiredError(DomainError):
    code = "token_expired"
    detail = "This link has expired. Ask for a new one."


class TokenUsedError(DomainError):
    code = "token_used"
    detail = "This link has already been used."


class EmailNotConfirmedError(DomainError):
    code = "email_not_confirmed"
    detail = "Confirm your email address first. Check your inbox for the link."
