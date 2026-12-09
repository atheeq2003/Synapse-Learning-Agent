"""The access log's paging cursor. Pure: strings in, strings out."""

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Cursor:
    """The last row of a page: the next page starts after it (newest first)."""

    occurred_at: datetime
    event_id: UUID


def encode_cursor(cursor: Cursor) -> str:
    raw = f"{cursor.occurred_at.isoformat()}|{cursor.event_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str) -> Cursor | None:
    """The cursor `encode_cursor` made, or None for anything else."""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        stamp, _, ident = raw.partition("|")
        occurred_at = datetime.fromisoformat(stamp)
        if occurred_at.tzinfo is None:
            return None
        return Cursor(occurred_at, UUID(ident))
    except (binascii.Error, ValueError):
        return None
