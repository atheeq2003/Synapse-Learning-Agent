"""Errors of the learner-key routes. Each has a fixed `detail`; none holds the key."""

from synapse.errors import DomainError


class ByoKeyFormatError(DomainError):
    code = "byo_key_format"
    detail = "That does not look like a provider key. Check it and try again."


class RequestKeyInUseError(DomainError):
    """The same request id was used to save a different key. Nothing is stored."""

    code = "request_key_reused"
    detail = "This request was already used for a different key. Start a new save."


class ByoKeysUnavailableError(DomainError):
    code = "byo_keys_unavailable"
    detail = "Saving your own LLM key is not set up on this instance."
