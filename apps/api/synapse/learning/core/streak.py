"""The practice streak: how many days in a row the learner completed a check or a review. Pure: no
clock, no database. The days are local days in the learner's zone and `today` is passed in.

A day counts when it holds at least one completed answer. Today counts only once it has one; until
then the streak runs from yesterday, because a day is not over while it is still going. A full
local day with no answer ends the streak.
"""

from collections.abc import Collection
from datetime import date, datetime, timedelta
from typing import Final

from synapse.learning.core.reminders import local_time

# The answers the learner completed themselves. Self-reports and inferred passes are not practice.
PRACTICE_KINDS: Final = frozenset({"check_answer", "probe_answer", "review", "explain_back"})

ONE_DAY: Final = timedelta(days=1)


def local_day(moment: datetime, zone: str) -> date:
    """The local calendar day of `moment` in `zone`. A zone that no longer resolves reads as UTC."""
    return local_time(moment, zone).day


def count(days: Collection[date], today: date) -> int:
    """The number of consecutive days, ending today or yesterday, that are in `days`."""
    cursor = today if today in days else today - ONE_DAY
    total = 0
    while cursor in days:
        total += 1
        cursor -= ONE_DAY
    return total
