"""Review reminders: the local day and hour a learner is in, when a reminder may go out, what
the email says, and the signed link that turns reminders off. Pure: no clock, no database, no
randomness. The time, the zone and the secret are passed in.

A learner gets at most one reminder per local day: the send row is keyed on the local date, and a
new send must also come at least `MIN_GAP` after the last one, so moving to another time zone
cannot make a second email the same day.
"""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MIN_GAP: Final = timedelta(hours=20)
UNSUBSCRIBE_PURPOSE: Final = b"reminders:unsubscribe"
MINUTES_PER_REVIEW: Final = 1


@dataclass(frozen=True, slots=True)
class LocalTime:
    day: date
    hour: int


def valid_zone(name: str) -> bool:
    """True for an IANA zone name the runtime knows (for example `Europe/London`)."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        # OSError: a name the file system refuses (for example, one too long for a path).
        return False
    return True


def local_time(now: datetime, zone: str) -> LocalTime:
    """The local day and hour at `now` in `zone`. A stored zone that no longer resolves reads as
    UTC (the settings only store zones that resolved when they were saved)."""
    tz: tzinfo
    try:
        tz = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        tz = UTC
    local = now.astimezone(tz)
    return LocalTime(local.date(), local.hour)


def is_reminder_time(at: LocalTime, reminder_hour: int) -> bool:
    """The reminder hour has come (or passed today, so a run that was late still sends)."""
    return at.hour >= reminder_hour


def may_send(now: datetime, last_queued: datetime | None) -> bool:
    """A new send needs `MIN_GAP` since the last one, whatever its local day."""
    return last_queued is None or now - last_queued >= MIN_GAP


def subject(due: int) -> str:
    """The subject and first line of the email: `3 reviews due. About 3 minutes.`"""
    noun = "review" if due == 1 else "reviews"
    minutes = due * MINUTES_PER_REVIEW
    unit = "minute" if minutes == 1 else "minutes"
    return f"{due} {noun} due. About {minutes} {unit}."


def unsubscribe_token(secret: bytes, user_id: UUID) -> str:
    """`<user id>.<HMAC>`: the signature covers the user id and this purpose only."""
    message = UNSUBSCRIBE_PURPOSE + b":" + str(user_id).encode()
    signature = hmac.new(secret, message, hashlib.sha256).hexdigest()
    return f"{user_id}.{signature}"


def read_unsubscribe_token(secret: bytes, token: str) -> UUID | None:
    """The user the token turns reminders off for, or None when it is not one this secret made."""
    user_part, separator, _ = token.partition(".")
    if not separator:
        return None
    try:
        user_id = UUID(user_part)
    except ValueError:
        return None
    expected = unsubscribe_token(secret, user_id)
    if not hmac.compare_digest(expected.encode(), token.encode()):
        return None
    return user_id
