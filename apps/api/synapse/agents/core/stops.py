"""Why an agent run ends. Pure: the values are what `agent_runs.stop_reason` stores."""

from enum import StrEnum


class StopReason(StrEnum):
    DONE = "done"
    MAX_STEPS = "max_steps"
    BUDGET = "budget"
    DEADLINE = "deadline"
    REPEAT = "repeat"
    REFUSED = "refused"
    BREAKER_OPEN = "breaker_open"
    UNROUTABLE = "unroutable"
    ERROR = "error"
