"""Sign-in session rules: when a session stops working, and when its last use is recorded.

Pure: the caller passes the current time in.
"""

from datetime import datetime, timedelta
from typing import Final, Literal

SessionState = Literal["active", "revoked", "idle"]

# A session unused for longer than this is over; any use before then keeps it going.
IDLE_LIMIT: Final = timedelta(days=30)
# `last_seen_at` is written at most this often, so most requests do not write at all.
TOUCH_INTERVAL: Final = timedelta(minutes=5)


def state(revoked_at: datetime | None, last_seen_at: datetime, now: datetime) -> SessionState:
    """`revoked` wins over `idle`; idle once strictly more than `IDLE_LIMIT` has passed."""
    if revoked_at is not None:
        return "revoked"
    if now - last_seen_at > IDLE_LIMIT:
        return "idle"
    return "active"


def needs_touch(last_seen_at: datetime, now: datetime) -> bool:
    """True when the last recorded use is more than `TOUCH_INTERVAL` old."""
    return now - last_seen_at > TOUCH_INTERVAL
