"""Which keys are plausible and what the API may show about a saved one. Pure."""

from typing import Final

PROVIDERS: Final = ("anthropic",)
MIN_LENGTH: Final = 20
MAX_LENGTH: Final = 512
SHOWN_CHARACTERS: Final = 4


def is_plausible(raw: str) -> bool:
    """A key is one run of printable characters of a sensible length. It is not checked with the
    provider here: an invalid key is found on first use, with a clear error."""
    key = raw.strip()
    return (
        MIN_LENGTH <= len(key) <= MAX_LENGTH
        and key.isascii()
        and key.isprintable()
        and not any(c.isspace() for c in key)
    )


def last_four(raw: str) -> str:
    return raw.strip()[-SHOWN_CHARACTERS:]


def associated_data(user_id: str, provider: str) -> bytes:
    """Binds a stored key to its learner and provider (see `seal`)."""
    return f"byo_keys|{user_id}|{provider}".encode()
