"""Rules of account deletion that need no database: when it may start and when it retries."""

from datetime import datetime, timedelta
from typing import Final

# A tutor reply still `streaming` after this long is dead (the sweeper fails it): the same figure
# as `tutor.core.history.STALE_AFTER_SECONDS`, kept equal by a test.
LEASE_SECONDS: Final = 300
CONFIRM_WORD: Final = "delete"
# The retry schedule of the deletion task: it reads these two figures, so the rule below and the
# retries it describes cannot drift apart.
BACKOFF_BASE_SECONDS: Final = 30
BACKOFF_MAX_SECONDS: Final = 3600


def leases_ended(newest_streaming_update: datetime | None, now: datetime) -> bool:
    """True when the user has no running job: no reply is streaming, or the one that was has
    gone silent for longer than its lease."""
    if newest_streaming_update is None:
        return True
    return newest_streaming_update <= now - timedelta(seconds=LEASE_SECONDS)


def agent_runs_ended(newest_lease: datetime | None, now: datetime) -> bool:
    """True when no agent run of the user has a live worker: no run is running, or every running
    run's lease has run out. A worker renews its lease while it works, so a live lease means a
    model call or a write may still be in flight."""
    return newest_lease is None or newest_lease <= now


def is_confirmed(typed: str) -> bool:
    """The learner typed the confirm word (any case, spaces around it ignored)."""
    return typed.strip().lower() == CONFIRM_WORD


def backoff_seconds(attempt: int) -> int:
    """Seconds to wait before retry number `attempt` (0 first): doubling, with a ceiling."""
    return int(min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** max(0, attempt)))
