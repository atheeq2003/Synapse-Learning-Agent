"""Email token rules: how long each kind lives, and whether one can still be used.

Pure: the caller passes the current time in.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

TokenPurpose = Literal["confirm_email", "reset_password"]
TokenState = Literal["valid", "expired", "used"]

LIFETIMES: Final[Mapping[TokenPurpose, timedelta]] = {
    "confirm_email": timedelta(hours=24),
    "reset_password": timedelta(hours=1),
}


@dataclass(frozen=True, slots=True)
class TokenTimes:
    expires_at: datetime
    used_at: datetime | None


def expires_at(purpose: TokenPurpose, now: datetime) -> datetime:
    return now + LIFETIMES[purpose]


def state(token: TokenTimes, now: datetime) -> TokenState:
    """`used` wins over `expired`; a token is expired from the instant `expires_at` is reached."""
    if token.used_at is not None:
        return "used"
    if now >= token.expires_at:
        return "expired"
    return "valid"
