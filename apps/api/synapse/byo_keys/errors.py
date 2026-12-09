"""Errors of the learner-key routes. Each has a fixed `detail`; none holds the key."""

from synapse.errors import DomainError


class ByoKeyFormatError(DomainError):
    code = "byo_key_format"
    detail = "That does not look like a provider key. Check it and try again."


class ByoKeysUnavailableError(DomainError):
    code = "byo_keys_unavailable"
    detail = "Saving your own LLM key is not set up on this instance."
