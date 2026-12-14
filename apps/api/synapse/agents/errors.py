"""Agent-layer errors. Messages are one line and name the problem, never a learner's text."""


class AgentsConfigError(Exception):
    """`config/agents.yaml` is missing, unreadable or wrong. The message names the problem."""
