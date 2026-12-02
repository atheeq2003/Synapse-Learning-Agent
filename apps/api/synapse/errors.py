"""Domain errors: what went wrong, in words safe to show any client.

Services raise these (never `HTTPException`); `synapse.http.problems` maps each `code` to an
HTTP status once and turns the error into a problem+json response. Each subclass sets a stable
snake_case `code` and a fixed `detail`; neither may hold user text, ids or other error text.
"""

from typing import ClassVar


class DomainError(Exception):
    code: ClassVar[str] = "domain_error"
    detail: ClassVar[str] = "The request could not be completed."

    def __init__(self) -> None:
        super().__init__(self.detail)


class NotFoundError(DomainError):
    """The resource does not exist, or belongs to another user (the two look the same)."""

    code = "not_found"
    detail = "The resource was not found."


class RateLimitedError(DomainError):
    """Too many attempts; try again after `retry_after` seconds."""

    code = "rate_limited"
    detail = "Too many requests. Try again later."

    def __init__(self, retry_after: int) -> None:
        super().__init__()
        self.retry_after = max(1, retry_after)
