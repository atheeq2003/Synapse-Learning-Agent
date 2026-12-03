"""Budget errors. Mapped to HTTP statuses in `synapse.http.problems`."""

from datetime import date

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


class BudgetConfigError(Exception):
    """`config/budgets.yaml` is missing, unreadable or wrong. The message names the problem."""
