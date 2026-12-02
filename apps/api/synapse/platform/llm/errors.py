"""Gateway errors. Each carries a short code and ids, never prompt, output or provider text.

Messages end up in Sentry, so they are built here from fixed words and identifiers only.
"""

from synapse.platform.llm.adapters.base import Usage


class LlmError(Exception):
    """Base of every gateway error. `code` is stable and safe to log."""

    code = "llm_error"

    def __init__(self, detail: str = "") -> None:
        self.detail = detail
        super().__init__(f"{self.code}: {detail}" if detail else self.code)


class LlmConfigError(LlmError):
    """The role map or price table is missing, unreadable or wrong."""

    code = "llm_config"


class LlmPromptError(LlmError):
    """A prompt id is malformed, unknown, or its file breaks the rules."""

    code = "llm_prompt"


class LlmProviderError(LlmError):
    """The provider call failed. `detail` is one of a few fixed reasons, not the provider's text.

    `usage` is set when the provider answered and billed tokens but the answer is unusable
    (`truncated`, `refused`), so the generation still records its cost.
    """

    code = "llm_provider"

    def __init__(self, detail: str = "", usage: Usage | None = None) -> None:
        self.usage = usage
        super().__init__(detail)


class LlmOutputInvalid(LlmError):  # noqa: N818 - the name callers and docs use
    """The model's answer is not valid for the output schema. `detail` lists field paths only."""

    code = "llm_output_invalid"
