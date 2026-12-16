"""The demo learner's fixture: its shape, its offsets and what it must hold. Pure: no file, no clock
and no database. The loader reads the YAML and passes the parsed data in.

Every time is an offset from the seed time (`-40d`, `-8h`). `moment` turns one into a datetime, so
a seed made on any day has the same story: the states it shows depend on the gaps between events,
not on the calendar.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

OFFSET_PATTERN: Final = re.compile(r"^-(\d{1,4})([dh])$")
MAX_OFFSET_DAYS: Final = 365

EvidenceKind = Literal["check_answer", "explain_back", "review", "self_report"]
Level = Literal["recall", "apply"]


class FixtureError(ValueError):
    """The fixture breaks a rule. The message names the rule, never the learner's text."""


def parse_offset(text: str) -> timedelta:
    """`-40d` or `-8h`: how far before the seed time an event happened. Anything else is refused."""
    found = OFFSET_PATTERN.match(text)
    if found is None:
        raise ValueError("an offset is -<days>d or -<hours>h")
    amount, unit = int(found.group(1)), found.group(2)
    if unit == "d":
        if amount > MAX_OFFSET_DAYS:
            raise ValueError(f"an offset reaches at most {MAX_OFFSET_DAYS} days back")
        return -timedelta(days=amount)
    return -timedelta(hours=amount)


def moment(seed: datetime, offset: str) -> datetime:
    """The time an offset names, counted from the seed time."""
    return seed + parse_offset(offset)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Concept(_Strict):
    key: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=400)


# A concept on a topic's stored map and its depth from the root: `[concept, depth]`.
TopicMapNode = tuple[str, Annotated[int, Field(ge=0, le=20)]]


class Topic(_Strict):
    key: str
    raw_text: str = Field(min_length=1, max_length=200)
    at: str
    root: str
    map: list[TopicMapNode] = Field(min_length=1)


class Evidence(_Strict):
    concept: str
    kind: EvidenceKind
    passed: bool
    at: str
    level: Level | None = None
    difficulty: Literal["easy", "medium", "hard"] = "medium"

    @model_validator(mode="after")
    def _level_only_on_checks(self) -> "Evidence":
        if self.kind == "check_answer" and self.level is None:
            raise ValueError("a check answer names its level")
        if self.kind != "check_answer" and self.level is not None:
            raise ValueError("only a check answer has a level")
        return self


class RelateLink(_Strict):
    """The familiar concept a reply builds on, and the earlier thread whose reply it points to."""

    concept: str
    thread: str


class Thread(_Strict):
    """One exchange in a tutor thread: the learner's question and the tutor's written reply."""

    key: str
    concept: str
    at: str
    question: str = Field(min_length=1, max_length=4000)
    reply: str = Field(min_length=1, max_length=4000)
    relate: RelateLink | None = None


class SessionRow(_Strict):
    label: str
    at: str
    user_agent: str = Field(min_length=1, max_length=200)
    country: str = Field(min_length=2, max_length=2)


# `[prerequisite, needs]`: the first concept is needed before the second.
Prerequisite = tuple[str, str]


class Fixture(_Strict):
    version: Literal[1]
    concepts: list[Concept] = Field(min_length=1)
    prerequisites: list[Prerequisite] = Field(default_factory=list)
    topics: list[Topic] = Field(min_length=1)
    evidence: list[Evidence] = Field(min_length=1)
    threads: list[Thread] = Field(default_factory=list)
    sessions: list[SessionRow] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> "Fixture":
        known = {c.key for c in self.concepts}
        _unique([c.key for c in self.concepts], "concept")
        _unique([t.key for t in self.topics], "topic")
        _unique([t.key for t in self.threads], "thread")
        _unique([s.label for s in self.sessions], "session")
        for prerequisite, needs in self.prerequisites:
            _known(prerequisite, known)
            _known(needs, known)
            if prerequisite == needs:
                raise ValueError("a concept is not its own prerequisite")
        for topic in self.topics:
            _known(topic.root, known)
            parse_offset(topic.at)
            for concept, _ in topic.map:
                _known(concept, known)
            _unique([concept for concept, _ in topic.map], "map concept")
            if dict(topic.map).get(topic.root) != 0:
                raise ValueError("a topic's map starts at its root, at depth 0")
        for item in self.evidence:
            _known(item.concept, known)
            parse_offset(item.at)
        threads = {t.key: t for t in self.threads}
        for thread in self.threads:
            _known(thread.concept, known)
            parse_offset(thread.at)
            if thread.relate is None:
                continue
            _known(thread.relate.concept, known)
            if thread.relate.thread not in threads:
                raise ValueError("a relate link names a thread of the fixture")
            earlier = threads[thread.relate.thread]
            if earlier.concept != thread.relate.concept:
                raise ValueError("a relate link's thread is on the concept it names")
            if parse_offset(earlier.at) >= parse_offset(thread.at):
                raise ValueError("a relate link points back to an earlier thread")
        for session in self.sessions:
            parse_offset(session.at)
        return self

    def tour_concepts(self) -> frozenset[str]:
        return frozenset(c.key for c in self.concepts)


def _unique(keys: list[str], what: str) -> None:
    if len(keys) != len(set(keys)):
        raise ValueError(f"a {what} key is used twice")


def _known(key: str, known: set[str]) -> None:
    if key not in known:
        raise ValueError("a reference names a concept the fixture does not define")


@dataclass(frozen=True, slots=True)
class PlayedEvidence:
    """One evidence row of the fixture, timed. `index` keeps the idempotency keys unique."""

    index: int
    concept: str
    kind: EvidenceKind
    level: Level | None
    passed: bool
    difficulty: Literal["easy", "medium", "hard"]
    at: datetime


def played_evidence(fixture: Fixture, seed: datetime) -> list[PlayedEvidence]:
    """The evidence in the order it is played: oldest first, the fixture's order for ties. A review
    is timed after the card it reviews, so the order is part of the story."""
    rows = [
        PlayedEvidence(
            index=index,
            concept=item.concept,
            kind=item.kind,
            level=item.level,
            passed=item.passed,
            difficulty=item.difficulty,
            at=moment(seed, item.at),
        )
        for index, item in enumerate(fixture.evidence)
    ]
    return sorted(rows, key=lambda row: (row.at, row.index))


def check(document: dict[str, Any]) -> Fixture:
    """Validate a parsed fixture document. FixtureError names the broken rule, never a value."""
    try:
        return Fixture.model_validate(document)
    except ValidationError as error:
        raise FixtureError(_reason(error)) from None


def _reason(error: ValidationError) -> str:
    first = error.errors()[0]
    message = str(first.get("msg", "the fixture is not valid"))
    message = message.removeprefix("Value error, ").strip()
    location = ".".join(str(part) for part in first.get("loc", ()) if isinstance(part, str))
    return f"{location}: {message}" if location else message
