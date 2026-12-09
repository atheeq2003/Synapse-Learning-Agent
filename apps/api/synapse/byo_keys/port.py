"""The gateway's view of learner keys: one short user transaction per lookup, no caching."""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from pydantic import SecretStr

from synapse.byo_keys import service
from synapse.byo_keys.cipher import KeyCipher
from synapse.platform.db import Database
from synapse.platform.llm.keys import LearnerKey
from synapse.platform.settings import Settings


class LearnerKeys:
    def __init__(
        self, database: Database, cipher: KeyCipher | None, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._cipher = cipher
        self._clock = clock

    async def resolve(self, user_id: UUID, provider: str) -> LearnerKey | None:
        async with self._database.user_tx(user_id) as uow:
            raw = await service.resolve(uow, self._cipher, provider=provider, now=self._clock())
        return None if raw is None else LearnerKey(provider, SecretStr(raw))


def learner_keys_for(
    settings: Settings, database: Database, cipher: KeyCipher | None, clock: Callable[[], datetime]
) -> LearnerKeys | None:
    """The gateway's key port on an instance that offers learner keys; None elsewhere, so the
    gateway never looks a key up."""
    return LearnerKeys(database, cipher, clock) if settings.flags().byo_keys else None
