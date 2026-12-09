"""What the gateway needs to use a learner's own provider key: look it up for a user.

The `byo_keys` module implements this; the gateway knows only the port. A port is given only on
an instance that offers learner keys, so with none the gateway never looks one up. The key value
leaves the port only inside the gateway, which makes the call and drops it.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr


@dataclass(frozen=True)
class LearnerKey:
    provider: str
    api_key: SecretStr

    def __repr__(self) -> str:  # never show the value, even in a debugger or a traceback
        return f"LearnerKey(provider={self.provider!r}, api_key=<redacted>)"


class KeyPort(Protocol):
    async def resolve(self, user_id: UUID, provider: str) -> LearnerKey | None:
        """The user's saved key for `provider`, or None. Raises `LlmKeyError` when unreadable."""
        ...
