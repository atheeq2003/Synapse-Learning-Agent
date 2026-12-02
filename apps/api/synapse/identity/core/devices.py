"""What the sessions page shows about a device and a place, and its paging cursor.

Pure: strings in, strings out. Nothing here keeps the user agent or an address.
"""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

UNKNOWN_DEVICE: Final = "Unknown device"

# Checked in order: Edge and Opera also say "Chrome", Chrome also says "Safari".
_BROWSERS: Final = (
    (re.compile(r"\b(?:Edg|EdgA|EdgiOS)/"), "Edge"),
    (re.compile(r"\bOPR/|\bOpera\b"), "Opera"),
    (re.compile(r"\bFirefox/|\bFxiOS/"), "Firefox"),
    (re.compile(r"\bChrome/|\bCriOS/"), "Chrome"),
    (re.compile(r"\bSafari/"), "Safari"),
)
# Android and iOS before the desktop systems: their agents also say "Linux" or "Mac OS X".
_SYSTEMS: Final = (
    (re.compile(r"\bAndroid\b"), "Android"),
    (re.compile(r"\biPhone\b|\biPad\b|\biPod\b"), "iOS"),
    (re.compile(r"\bWindows\b"), "Windows"),
    (re.compile(r"\bMac OS X\b|\bMacintosh\b"), "macOS"),
    (re.compile(r"\bCrOS\b"), "ChromeOS"),
    (re.compile(r"\bLinux\b|\bX11\b"), "Linux"),
)
# Proxies answer these when they cannot place the client.
_NO_COUNTRY: Final = frozenset({"XX", "T1"})


def device_label(user_agent: str | None) -> str:
    """ "Chrome on Windows", "Chrome", "Windows" or "Unknown device"."""
    if not user_agent:
        return UNKNOWN_DEVICE
    browser = next((name for pattern, name in _BROWSERS if pattern.search(user_agent)), None)
    system = next((name for pattern, name in _SYSTEMS if pattern.search(user_agent)), None)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or UNKNOWN_DEVICE


def country_code(value: str | None) -> str | None:
    """A two-letter code in upper case, or None for anything else (including "XX" and "T1")."""
    if value is None:
        return None
    raw = value.strip()
    # Checked before upper-casing: "ß" becomes "SS".
    if len(raw) != 2 or not raw.isascii() or not raw.isalpha():
        return None
    code = raw.upper()
    return None if code in _NO_COUNTRY else code


@dataclass(frozen=True, slots=True)
class Cursor:
    """The last row of a page: the next page starts after it (newest first)."""

    created_at: datetime
    session_id: UUID


def encode_cursor(cursor: Cursor) -> str:
    raw = f"{cursor.created_at.isoformat()}|{cursor.session_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str) -> Cursor | None:
    """The cursor `encode_cursor` made, or None for anything else."""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        stamp, _, ident = raw.partition("|")
        created_at = datetime.fromisoformat(stamp)
        if created_at.tzinfo is None:
            return None
        return Cursor(created_at, UUID(ident))
    except (binascii.Error, ValueError):
        return None
