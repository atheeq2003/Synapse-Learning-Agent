"""Pure helpers for reduced mode: what a call keeps when a learner is past their soft cap."""

from collections.abc import Sequence

from synapse.platform.llm.adapters.base import Message


def shorten_history(messages: Sequence[Message], keep: int) -> tuple[Message, ...]:
    """The last `keep` messages, starting on a learner line: a conversation sent to a provider
    opens with the user. An empty result means the caller sends its prompt text alone."""
    kept = list(messages[-keep:]) if keep < len(messages) else list(messages)
    while kept and kept[0].role != "user":
        kept.pop(0)
    return tuple(kept)
