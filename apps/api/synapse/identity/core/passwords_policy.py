"""The password rule: 12 to 128 characters, nothing else (no composition rules)."""

from typing import Final

MIN_LENGTH: Final = 12
MAX_LENGTH: Final = 128


def is_allowed(password: str) -> bool:
    """True when the password's length, in characters, is within the bounds."""
    return MIN_LENGTH <= len(password) <= MAX_LENGTH
