"""Rules of the Memory page list. Pure: no clock, no database.

A row is a concept the learner has evidence or memory notes on. Rows are ordered by their last
activity, newest first (ties by concept id), filtered by a name search, and read in pages with an
opaque cursor that names the last row of the page before.
"""

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

DEFAULT_LIMIT: Final = 20
MAX_LIMIT: Final = 50
MAX_QUERY_CHARS: Final = 100
# The most notes one row expands to.
MAX_NOTES: Final = 50


class BadCursorError(ValueError):
    """The cursor was not made by `encode_cursor`."""


@dataclass(frozen=True, slots=True)
class Activity:
    concept_id: UUID
    last_at: datetime


def merge_activity(*sources: Mapping[UUID, datetime]) -> list[Activity]:
    """One entry per concept with its newest time across all sources, newest first."""
    newest: dict[UUID, datetime] = {}
    for source in sources:
        for concept_id, at in source.items():
            if concept_id not in newest or at > newest[concept_id]:
                newest[concept_id] = at
    return sorted(
        (Activity(c, at) for c, at in newest.items()),
        key=lambda a: (a.last_at, a.concept_id),
        reverse=True,
    )


def clean_query(query: str | None) -> str:
    """The search text as compared: spaces tidied, case folded, capped. Empty matches all."""
    if not query:
        return ""
    return " ".join(query.split())[:MAX_QUERY_CHARS].casefold()


def matches(name: str, query: str) -> bool:
    """`query` must already be cleaned."""
    return query in " ".join(name.split()).casefold()


def encode_cursor(activity: Activity) -> str:
    raw = f"{activity.last_at.isoformat()}|{activity.concept_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> Activity:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        at, concept = base64.urlsafe_b64decode(padded.encode()).decode().split("|")
        last_at = datetime.fromisoformat(at)
        if last_at.tzinfo is None:
            raise BadCursorError
        return Activity(UUID(concept), last_at)
    except ValueError as error:  # also bad base64 and bad UTF-8
        raise BadCursorError from error


def page(
    rows: Sequence[Activity], *, after: Activity | None, limit: int
) -> tuple[list[Activity], Activity | None]:
    """The rows after `after` (in the order of `rows`, newest first), at most `limit`, and the
    cursor row for the next page (None when this is the last page)."""
    start = rows
    if after is not None:
        key = (after.last_at, after.concept_id)
        start = [r for r in rows if (r.last_at, r.concept_id) < key]
    chosen = list(start[:limit])
    more = len(start) > limit
    return chosen, (chosen[-1] if more and chosen else None)
