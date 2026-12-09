"""AES-256-GCM for one stored key. Pure: the key, nonce and associated data come in as values.

The stored form is a key version, a 12-byte nonce and the ciphertext (the tag is part of it). The
associated data binds the ciphertext to one learner and one provider, so a row copied to another
row fails to open. Errors say what happened and never hold the key or its text.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
CURRENT_VERSION: Final = 1


class KeyVersionUnknownError(Exception):
    """The stored key was sealed with a key version this instance does not hold."""


class KeyUnreadableError(Exception):
    """The stored key does not open: wrong key, altered bytes, or another row's data."""


@dataclass(frozen=True, slots=True)
class Sealed:
    version: int
    nonce: bytes
    ciphertext: bytes


def seal(plaintext: str, *, key: bytes, version: int, nonce: bytes, aad: bytes) -> Sealed:
    if len(key) != KEY_BYTES:
        raise ValueError("the encryption key must be 32 bytes")
    if len(nonce) != NONCE_BYTES:
        raise ValueError("the nonce must be 12 bytes")
    return Sealed(version, nonce, AESGCM(key).encrypt(nonce, plaintext.encode(), aad))


def open_sealed(sealed: Sealed, *, keys: Mapping[int, bytes], aad: bytes) -> str:
    key = keys.get(sealed.version)
    if key is None:
        raise KeyVersionUnknownError(f"stored key version {sealed.version} is not configured")
    try:
        return AESGCM(key).decrypt(sealed.nonce, sealed.ciphertext, aad).decode()
    except InvalidTag:
        message = f"stored key does not open with key version {sealed.version}"
        raise KeyUnreadableError(message) from None
