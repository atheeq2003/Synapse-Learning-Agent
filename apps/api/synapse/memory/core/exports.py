"""Export archives: the schema version, the sections, the timing rules and the link check.

Pure: the caller passes the time and the secret. No database, no clock, no storage.
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

EXPORT_VERSION: Final = 1
ARCHIVE_SECTIONS: Final[tuple[str, ...]] = (
    "account",
    "topics",
    "knowledge_states",
    "evidence_log",
    "episodic_entries",
    "tutor_threads",
    "misconception_flags",
    "agent_runs",
    "agent_steps",
    "study_plans",
)
# An archive is kept for 24 hours after it is ready, then the sweep deletes it.
RETENTION: Final = timedelta(hours=24)
# A download link (the redirect target) is valid for five minutes.
LINK_SECONDS: Final = 300
# Retries for a transient failure: the countdown before each retry, in seconds. When these run
# out the row is failed.
RETRY_COUNTDOWNS: Final[tuple[int, ...]] = (5, 15, 45, 135)
# A row that is taken for a run holds it this long before another worker may take it again.
LEASE: Final = timedelta(minutes=10)
# A run that takes the row more often than this (each run ended without a verdict, for example
# the worker died) fails the row, so a row that crashes every run is not taken forever.
MAX_ATTEMPTS: Final = len(RETRY_COUNTDOWNS) + 1


def storage_key(export_id: UUID) -> str:
    """The object key of an archive. It names the export only: no user id, no content."""
    return f"{export_id}.json"


def expires_at(ready_at: datetime) -> datetime:
    return ready_at + RETENTION


def is_expired(expires: datetime, now: datetime) -> bool:
    return now >= expires


def retry_countdown(attempt: int) -> int | None:
    """Seconds to wait before retry number `attempt` (1 for the first retry), or None when the
    retries are used up and the export is failed."""
    if attempt < 1 or attempt > len(RETRY_COUNTDOWNS):
        return None
    return RETRY_COUNTDOWNS[attempt - 1]


def build_archive(sections: Mapping[str, list[dict[str, Any]]], generated_at: datetime) -> bytes:
    """The JSON archive: `export_version`, the generation time and one list per section.

    Every section of `ARCHIVE_SECTIONS` must be present (an empty list when there is nothing),
    and no other key is written.
    """
    missing = [name for name in ARCHIVE_SECTIONS if name not in sections]
    extra = [name for name in sections if name not in ARCHIVE_SECTIONS]
    if missing or extra:
        raise ValueError(f"archive sections differ: missing {missing}, extra {extra}")
    document = {
        "export_version": EXPORT_VERSION,
        "generated_at": generated_at.isoformat(),
        "sections": {name: list(sections[name]) for name in ARCHIVE_SECTIONS},
    }
    return json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")


def link_signature(secret: bytes, key: str, expires_epoch: int) -> str:
    """The HMAC that makes a local download link valid for one key until one time."""
    message = f"GET\n{key}\n{expires_epoch}".encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def link_valid(secret: bytes, key: str, expires_epoch: int, signature: str, now_epoch: int) -> bool:
    """True when the signature matches and the link has not expired."""
    if now_epoch >= expires_epoch:
        return False
    return hmac.compare_digest(link_signature(secret, key, expires_epoch), signature)
