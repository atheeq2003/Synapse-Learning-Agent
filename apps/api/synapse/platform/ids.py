"""Primary keys made in the app: UUIDv7 (RFC 9562), time-ordered so new rows sort last.

Python 3.13 has no `uuid.uuid7`, so this builds one: 48 bits of Unix time in milliseconds, the
version, 12 bits that count up within one millisecond (so ids from this process always sort in
the order they were made), the variant, and 62 random bits.
"""

import secrets
import threading
import time
from typing import Final
from uuid import UUID

_TIME_MASK: Final = (1 << 48) - 1
_SEQUENCE_MAX: Final = (1 << 12) - 1
# A new millisecond starts its counter at a random value below half, leaving room to count up.
_SEQUENCE_START_BITS: Final = 11

_lock = threading.Lock()
_last_ms = 0
_last_sequence = 0


def new_id() -> UUID:
    """A new UUIDv7, greater than every id this process made before."""
    global _last_ms, _last_sequence  # one clock and counter per process
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms > _last_ms:
            sequence = secrets.randbits(_SEQUENCE_START_BITS)
        else:  # the same millisecond, or the clock went back: keep counting from the last id
            ms = _last_ms
            sequence = _last_sequence + 1
            if sequence > _SEQUENCE_MAX:
                ms += 1
                sequence = secrets.randbits(_SEQUENCE_START_BITS)
        _last_ms, _last_sequence = ms, sequence
    value = (ms & _TIME_MASK) << 80 | 0x7 << 76 | sequence << 64 | 0b10 << 62 | secrets.randbits(62)
    return UUID(int=value)


def id_time_ms(value: UUID) -> int:
    """The Unix time in milliseconds stored in a UUIDv7."""
    return value.int >> 80
