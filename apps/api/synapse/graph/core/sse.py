"""Server-sent events text: one frame per event, comments for pings, resume ids.

Pure string work. A frame carries the stream entry id when the event came from Redis, so the
browser's `Last-Event-ID` is an id the API can resume from; a snapshot frame has none.
"""

import re
from typing import Final

# A Redis Stream entry id: milliseconds and a sequence number.
_ENTRY_ID: Final = re.compile(r"^[0-9]{1,20}-[0-9]{1,20}$")
FIRST_ENTRY: Final = "0-0"
_MAX_PART: Final = 2**64 - 1  # Redis refuses an id part above an unsigned 64-bit number


def comment(text: str) -> str:
    """A line the browser ignores; it keeps proxies from closing a quiet connection."""
    if "\n" in text or "\r" in text:
        raise ValueError("A comment is one line.")
    return f": {text}\n\n"


def frame(event: str, data: str, entry_id: str | None = None) -> str:
    """One event: `id` (when known), `event` and `data`. `data` is one line of JSON."""
    if any("\n" in field or "\r" in field for field in (data, event, entry_id or "")):
        raise ValueError("A frame field is one line.")
    head = f"id: {entry_id}\n" if entry_id is not None else ""
    return f"{head}event: {event}\ndata: {data}\n\n"


def parse_last_event_id(value: str | None) -> str | None:
    """The entry id to resume after, or None when the header is absent or not an entry id."""
    if value is None:
        return None
    value = value.strip()
    if not _ENTRY_ID.match(value):
        return None
    return value if all(int(part) <= _MAX_PART for part in value.split("-")) else None
