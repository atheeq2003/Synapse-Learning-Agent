"""Budget errors. Mapped to HTTP statuses in `synapse.http.problems`."""

from datetime import date, datetime

from synapse.errors import DomainError


class BudgetExceededError(DomainError):
    """The call would pass the account's monthly budget. It was refused before it ran."""

    code = "budget_exceeded"
    detail = "This month's budget is used up."

    def __init__(self, resets_on: date | None = None) -> None:
        super().__init__()
        self.resets_on = resets_on
        if resets_on is not None:
            # The one error whose words hold a date: the instance copy shadows the class text.
            text = f"This month's budget is used up. It resets on {resets_on.isoformat()}."
            self.__dict__["detail"] = text
            self.args = (text,)


class BreakerOpenError(DomainError):
    """The instance's daily spend limit is reached: calls on the instance key stop until the
    breaker resets. Cached maps and existing threads do not call the provider and keep working."""

    code = "breaker_open"
    detail = "The service has reached its spending limit for today."

    def __init__(self, resets_at: datetime | None = None) -> None:
        super().__init__()
        self.resets_at = resets_at
        if resets_at is not None:
            text = f"{self.detail} It resets at {resets_at.isoformat()}."
            self.__dict__["detail"] = text
            self.args = (text,)


class MapAllowanceExceededError(DomainError):
    """The user started all the new maps they may start today. Cached maps are not limited."""

    code = "map_allowance_exceeded"
    detail = "You have used today's new maps."

    def __init__(self, resets_at: datetime | None = None) -> None:
        super().__init__()
        self.resets_at = resets_at
        if resets_at is not None:
            text = f"{self.detail} The allowance resets at {resets_at.isoformat()}."
            self.__dict__["detail"] = text
            self.args = (text,)


class BudgetConfigError(Exception):
    """`config/budgets.yaml` is missing, unreadable or wrong. The message names the problem."""
