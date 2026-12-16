"""The demo account's rules: its address, how long a visitor's session lasts, and where that
session is kept. Pure: no I/O, so the rules are tested without Redis or a database."""

from typing import Final

# The reserved `.invalid` domain can never receive mail, and no one can sign in to it: its
# password is a random value nobody keeps.
DEMO_EMAIL: Final = "demo@synapse.invalid"
DEMO_SESSION_TTL_SECONDS: Final = 2 * 60 * 60
_KEY_PREFIX: Final = "syn:demosess:"


def demo_session_key(token_digest_hex: str) -> str:
    """The Redis key of a visitor session, from the hex SHA-256 of its cookie token."""
    if len(token_digest_hex) != 64 or any(c not in "0123456789abcdef" for c in token_digest_hex):
        raise ValueError("A token digest is 64 lowercase hex characters.")
    return _KEY_PREFIX + token_digest_hex
