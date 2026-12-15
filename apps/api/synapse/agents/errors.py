"""Agent-layer errors. Messages are one line and name the problem, never a learner's text.

The domain errors here map to HTTP statuses in `synapse.http.problems` (their codes are listed
there). `AgentsConfigError` is raised at startup and is not a client error.
"""

from datetime import datetime

from synapse.errors import DomainError, RateLimitedError


class AgentsConfigError(Exception):
    """`config/agents.yaml` is missing, unreadable or wrong. The message names the problem."""


class DemoRefusedError(DomainError):
    """The shared demo account cannot start agent runs."""

    code = "demo_refused"
    detail = "The demo account cannot start agent runs. Sign in with your own account."


class PlanDeadlineError(DomainError):
    """A planning run's deadline is before today, so there are no days to plan."""

    code = "plan_deadline_passed"
    detail = "The deadline has passed. Choose a date from today on."


class AgentDailyLimitError(RateLimitedError):
    """The learner has started all the runs they may start today. The words say when it resets."""

    code = "agent_daily_limit"
    detail = "You have used today's agent runs."

    def __init__(self, retry_after: int, resets_at: datetime | None = None) -> None:
        super().__init__(retry_after)
        if resets_at is not None:
            text = f"{self.detail} They reset at {resets_at.isoformat()}."
            self.__dict__["detail"] = text
            self.args = (text,)
