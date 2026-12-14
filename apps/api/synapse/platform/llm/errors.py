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


class LlmToolsUnsupportedError(LlmError):
    """A tool step was asked of a role whose model, or whose adapter, cannot make tool calls. It is
    refused before any call starts, so nothing is reserved or recorded."""

    code = "llm_tools_unsupported"


class LlmOutputInvalid(LlmError):  # noqa: N818 - the name callers and docs use
    """The model's answer is not valid for the output schema. `detail` lists field paths only."""

    code = "llm_output_invalid"


class LlmKeyError(LlmError):
    """A learner's own provider key cannot be used. `reason` is one of `invalid` (the provider
    refused the key), `out_of_credit` (the key's account has no credit), `unreadable` (it cannot
    be decrypted) or `unavailable` (this instance has no key to open it with). The message names
    the provider and the reason, never the key. There is no fallback to the instance key."""

    code = "llm_key"

    def __init__(self, reason: str, provider: str) -> None:
        self.reason = reason
        self.provider = provider
        super().__init__(f"{provider}:{reason}")
