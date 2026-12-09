"""The one place that holds the encryption key. Nonces are random per seal, never reused."""

import base64
import secrets
from collections.abc import Mapping

from pydantic import SecretStr

from synapse.byo_keys.core.seal import (
    CURRENT_VERSION,
    NONCE_BYTES,
    Sealed,
    open_sealed,
    seal,
)
from synapse.platform.settings import Settings


class KeyCipher:
    def __init__(self, master: bytes, version: int = CURRENT_VERSION) -> None:
        self._keys: Mapping[int, bytes] = {version: master}
        self._version = version

    def seal(self, plaintext: str, aad: bytes) -> Sealed:
        return seal(
            plaintext,
            key=self._keys[self._version],
            version=self._version,
            nonce=secrets.token_bytes(NONCE_BYTES),
            aad=aad,
        )

    def open(self, sealed: Sealed, aad: bytes) -> str:
        return open_sealed(sealed, keys=self._keys, aad=aad)


def cipher_from_settings(settings: Settings) -> KeyCipher | None:
    """The cipher for this instance, or None when `KEY_ENCRYPTION_KEY` is not set."""
    value: SecretStr | None = settings.key_encryption_key
    if value is None:
        return None
    return KeyCipher(base64.b64decode(value.get_secret_value(), validate=True))
