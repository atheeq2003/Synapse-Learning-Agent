"""Deciding which stored concepts might be the same idea as a new name. Pure."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict

SIMILARITY_THRESHOLD: Final = 0.8
MAX_CANDIDATES: Final = 3
_SPACES: Final = re.compile(r"\s+")


class MatchVerdict(BaseModel):
    """What the `small` model says about one candidate: content only, never a decision to merge."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    same_idea: bool


@dataclass(frozen=True, slots=True)
class Neighbour:
    """A stored concept near a new name, with its cosine similarity (1 is identical)."""

    concept_id: UUID
    name: str
    description: str
    similarity: float


def clean_name(name: str) -> str:
    """The name as it is stored: trimmed, one space between words, capitals kept."""
    return _SPACES.sub(" ", name.strip())


def name_key(name: str) -> str:
    """The form names are compared and stored by: trimmed, one space between words, lower case."""
    return clean_name(name).lower()


def candidates(
    neighbours: Iterable[Neighbour],
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    limit: int = MAX_CANDIDATES,
) -> list[Neighbour]:
    """Neighbours at or above `threshold`, most similar first, at most `limit`."""
    close = [n for n in neighbours if n.similarity >= threshold]
    close.sort(key=lambda n: (-n.similarity, str(n.concept_id)))
    return close[:limit]
