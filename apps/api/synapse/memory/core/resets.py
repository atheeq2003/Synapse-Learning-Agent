"""Memory reset timing rules: the retry schedule, the lease and when to give up.

Pure: the caller passes the attempt number. No database, no clock.
"""

from datetime import timedelta
from typing import Final

# Retries for a failure that may pass (a database that is down, a tutor reply still streaming,
# rows written while the reset ran): the countdown before each retry, in seconds. Together they
# outlast the lease of a dead streaming reply. When these run out the row is failed.
RETRY_COUNTDOWNS: Final[tuple[int, ...]] = (10, 30, 90, 270, 810)
# A row taken for a run is held this long before another worker may take it again.
LEASE: Final = timedelta(minutes=5)
# A run that takes the row more often than this (each run ended without a verdict, for example
# the worker died) fails the row.
MAX_ATTEMPTS: Final = len(RETRY_COUNTDOWNS) + 1
# The first message may take this long before the sweep sends the row again.
FIRST_MESSAGE_GRACE: Final = timedelta(seconds=60)
FAILED_CODE: Final = "reset_failed"


def retry_countdown(attempt: int) -> int | None:
    """Seconds to wait before retry number `attempt` (1 for the first retry), or None when the
    retries are used up and the reset is failed."""
    if attempt < 1 or attempt > len(RETRY_COUNTDOWNS):
        return None
    return RETRY_COUNTDOWNS[attempt - 1]
