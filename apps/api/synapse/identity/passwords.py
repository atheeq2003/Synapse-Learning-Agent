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


# A fixed argon2id hash of a throwaway password, made with the hasher's current parameters (a
# unit test fails when they change), so verifying against it costs what a real verify costs.
DUMMY_HASH: Final = (
    "$argon2id$v=19$m=65536,t=3,p=4$Fs5yTXKZmq1/6+k86W2d7g"
    "$pYOhMVzBJwmIRMLuLg7omSf3cd7byGrLdF7u12YEWKw"
)


async def verify_against_dummy(password: str) -> None:
    """One verify against a fixed hash, so an unknown email takes as long as a wrong password."""
    await verify_password(DUMMY_HASH, password)
