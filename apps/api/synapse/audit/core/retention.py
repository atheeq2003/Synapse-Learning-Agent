"""How long audit entries are kept. Pure: the caller passes the time."""

from datetime import datetime, timedelta

RETENTION: timedelta = timedelta(days=365)


def cutoff(now: datetime) -> datetime:
    """Entries that happened before this instant are expired and may be deleted."""
    return now - RETENTION
