"""The deletion tombstone list, used after a restore. Pure: no database, no clock.

A tombstone is the `user_ref` of a deleted account: a keyed hash of its id, never the id. A
backup taken before an account was deleted brings that account back when it is restored, so the
accounts whose reference is on the list are deleted again.
"""

import re
from collections.abc import Mapping, Set
from uuid import UUID

_REFERENCE = re.compile(r"[0-9a-f]{64}")


def parse(text: str) -> frozenset[str]:
    """The references in a list with one per line. Blank lines are skipped.

    `ValueError` names the line number of the first line that is not a reference. It never
    repeats the line, so a mistyped list cannot leak into a log or a terminal.
    """
    references: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        value = line.strip()
        if not value:
            continue
        if _REFERENCE.fullmatch(value) is None:
            raise ValueError(f"line {number} is not a user reference")
        references.add(value)
    return frozenset(references)


def due(references: Mapping[UUID, str], listed: Set[str]) -> dict[UUID, str]:
    """The accounts (id to reference) whose reference is on the list, in id order."""
    return {user_id: ref for user_id, ref in sorted(references.items()) if ref in listed}
