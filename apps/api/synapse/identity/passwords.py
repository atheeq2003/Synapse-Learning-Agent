"""Password hashing with argon2id (argon2-cffi defaults).

Hashing is slow on purpose, so it runs in a worker thread and never blocks the event loop.
"""

from typing import Final

from anyio import to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher: Final = PasswordHasher()  # argon2id with the library's current recommended cost


async def hash_password(password: str) -> str:
    return await to_thread.run_sync(_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    """True only when `password` matches; a malformed hash is a mismatch, not an error."""

    def verify() -> bool:
        try:
            return _hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    return await to_thread.run_sync(verify)
