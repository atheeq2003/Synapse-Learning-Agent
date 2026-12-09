"""Learner keys: save, list, delete, and the one read the gateway makes. The caller owns the
transaction (a learner's `user_tx`); row-level security limits every statement to that learner."""

import hmac
from dataclasses import dataclass
from datetime import date, datetime

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.byo_keys import repository
from synapse.byo_keys.cipher import KeyCipher
from synapse.byo_keys.core import rules
from synapse.byo_keys.core.seal import KeyUnreadableError, KeyVersionUnknownError, Sealed
from synapse.byo_keys.errors import (
    ByoKeyFormatError,
    ByoKeysUnavailableError,
    RequestKeyInUseError,
)
from synapse.errors import NotFoundError
from synapse.platform.db import UnitOfWork
from synapse.platform.ids import new_id
from synapse.platform.llm.errors import LlmKeyError


@dataclass(frozen=True, slots=True)
class KeyMeta:
    """What the API may show about a saved key. Never the key itself."""

    provider: str
    last_four: str
    added_on: date


def _meta(provider: str, last_four: str, saved_at: datetime) -> KeyMeta:
    return KeyMeta(provider, last_four, saved_at.date())


async def save(
    uow: UnitOfWork,
    cipher: KeyCipher | None,
    *,
    provider: str,
    raw_key: str,
    request_key: str,
    now: datetime,
) -> KeyMeta:
    """Store the learner's key for `provider`, replacing any earlier one. A retry with the same
    `request_key` returns the saved key's metadata and writes nothing."""
    if cipher is None:
        raise ByoKeysUnavailableError()
    if not rules.is_plausible(raw_key):
        raise ByoKeyFormatError()
    user_id = uow.scope.user_id
    existing = await repository.one(uow.session, user_id, provider)
    if existing is not None and existing.saved_request_key == request_key:
        # A retry of the same save: it must be the same key, or the request id was misused and
        # the learner would believe a key is saved that is not. Compare inside the cipher only.
        saved = cipher.open(
            Sealed(existing.key_version, existing.nonce, existing.ciphertext),
            rules.associated_data(str(user_id), provider),
        )
        if not hmac.compare_digest(saved, raw_key.strip()):
            raise RequestKeyInUseError()
        return _meta(provider, existing.last_four, existing.created_at)
    sealed = cipher.seal(raw_key.strip(), rules.associated_data(str(user_id), provider))
    last_four = rules.last_four(raw_key)
    await repository.upsert(
        uow.session,
        key_id=new_id(),
        user_id=user_id,
        provider=provider,
        key_version=sealed.version,
        nonce=sealed.nonce,
        ciphertext=sealed.ciphertext,
        last_four=last_four,
        now=now,
        request_key=request_key,
    )
    await audit.record(
        uow, EventType.BYO_KEY_SAVED, Actor.user(user_id), Result.SUCCESS, None, now=now
    )
    return _meta(provider, last_four, now)


async def list_keys(uow: UnitOfWork) -> list[KeyMeta]:
    rows = await repository.all_for(uow.session, uow.scope.user_id)
    return [_meta(row.provider, row.last_four, row.created_at) for row in rows]


async def delete(uow: UnitOfWork, *, provider: str, now: datetime) -> None:
    """Remove the learner's key for `provider`. 404 when there is none."""
    user_id = uow.scope.user_id
    if not await repository.delete(uow.session, user_id, provider):
        raise NotFoundError()
    await audit.record(
        uow, EventType.BYO_KEY_DELETED, Actor.user(user_id), Result.SUCCESS, None, now=now
    )


async def resolve(
    uow: UnitOfWork, cipher: KeyCipher | None, *, provider: str, now: datetime
) -> str | None:
    """The learner's key for `provider` in plain text, for the gateway's one call; None when they
    have none. A saved key that cannot be opened is an error, never a silent fallback. The first
    use is audited once."""
    user_id = uow.scope.user_id
    stored = await repository.one(uow.session, user_id, provider)
    if stored is None:
        return None
    if cipher is None:
        # Keys are saved, but this instance has no key to open them with: not the learner's fault.
        raise LlmKeyError("unavailable", provider)
    sealed = Sealed(stored.key_version, stored.nonce, stored.ciphertext)
    try:
        key = cipher.open(sealed, rules.associated_data(str(user_id), provider))
    except (KeyVersionUnknownError, KeyUnreadableError):
        raise LlmKeyError("unreadable", provider) from None
    if stored.first_used_at is None and await repository.mark_used(
        uow.session, user_id, provider, now
    ):
        await audit.record(
            uow, EventType.BYO_KEY_FIRST_USED, Actor.user(user_id), Result.SUCCESS, None, now=now
        )
    return key
