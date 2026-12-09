"""What a learner knows, from their evidence (AD-3). Pure: no clock, no database.

`config_version: 0` is the pre-v0.3 "Known" rule: a concept is Known when it, or a concept that
depends on it, has a passed verification (`check_answer`), probe answer (`probe_answer`) or
inferred pass (`inferred_pass`: the probe's explicit row for each prerequisite of a concept the
learner passed). Everything else is Unknown. Passing a concept proves its prerequisites too.
A `chat_signal` (a hint read from a finished tutor thread) is logged and changes nothing, and so
does a `memory_edit` (the learner deleted one of their memory notes).
Evidence only adds Known concepts, with one exception: a negative `self_report`
("I don't know this") makes its own concept Unknown again until a later pass. A positive
`self_report` changes nothing.

`prerequisites` maps a concept to its direct prerequisites (the sources of its
`prerequisite_of` edges). The same function runs when an event is recorded and when a user's
events are replayed, so a replay must give the stored states.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

# The label of rows written before mastery config 1. Rows written since carry the label of
# the mastery config they were scored under (`learning.config`). The Known rule itself does not
# depend on the mastery weights.
CONFIG_VERSION: Final = "0"

State = Literal["unknown", "known"]
UNKNOWN: Final[State] = "unknown"
KNOWN: Final[State] = "known"

# Evidence kinds that count as a pass under config 0.
PASSING_KINDS: Final = frozenset({"check_answer", "probe_answer", "inferred_pass"})

Prerequisites = Mapping[UUID, Iterable[UUID]]


@dataclass(frozen=True, slots=True)
class Evidence:
    """One stored event as the rule sees it."""

    seq: int
    concept_id: UUID
    kind: str
    passed: bool


def counts_as_pass(event: Evidence) -> bool:
    return event.passed and event.kind in PASSING_KINDS


def prerequisite_closure(concept_id: UUID, prerequisites: Prerequisites) -> frozenset[UUID]:
    """Every concept `concept_id` depends on, directly or not. Safe on a cyclic input."""
    seen: set[UUID] = set()
    pending = [concept_id]
    while pending:
        for source in prerequisites.get(pending.pop(), ()):
            if source not in seen:
                seen.add(source)
                pending.append(source)
    seen.discard(concept_id)
    return frozenset(seen)


def clears(event: Evidence) -> bool:
    """True for "I don't know this": a negative self-report puts its own concept back to
    Unknown. A later pass of the concept or of a dependent restores it."""
    return event.kind == "self_report" and not event.passed


def step(known: frozenset[UUID], event: Evidence, prerequisites: Prerequisites) -> frozenset[UUID]:
    """The Known set after one more event. Only a pass adds to it; only "I don't know this"
    removes from it, and only its own concept."""
    if clears(event):
        return known - {event.concept_id}
    if not counts_as_pass(event):
        return known
    return known | {event.concept_id} | prerequisite_closure(event.concept_id, prerequisites)


def replay(events: Iterable[Evidence], prerequisites: Prerequisites) -> frozenset[UUID]:
    """The Known set from a user's events, in `seq` order."""
    known: frozenset[UUID] = frozenset()
    for event in sorted(events, key=lambda e: e.seq):
        known = step(known, event, prerequisites)
    return known


def merged_stored(own: tuple[str, int] | None, older: Iterable[tuple[str, int]]) -> str | None:
    """The stored state of a concept that older ids were merged into. Each row is
    `(state, updated_seq)`. The surviving id's own row wins; otherwise the newest older row does
    (so a later clear beats an earlier Known); with no rows there is nothing stored."""
    if own is not None:
        return own[0]
    newest = max(older, key=lambda row: row[1], default=None)
    return None if newest is None else newest[0]


def effective_state(stored: State | None, now: datetime) -> State:
    """The state to show at `now`. Under config 0 nothing fades, so it is the stored state, and a
    concept with no row is Unknown. Later configs use the clock here (Fading)."""
    del now
    return KNOWN if stored == KNOWN else UNKNOWN
