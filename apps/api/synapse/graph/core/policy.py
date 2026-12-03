"""The content policy for typed topics. Pure: rules and the shape of the classifier's answer.

A topic is refused when it hits the denylist here or when the `small`-role classifier says it is
outside the policy. `POLICY_VERSION` changes whenever either changes; it is recorded on base maps.
"""

import re
import unicodedata
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

POLICY_VERSION: Final = "policy-1"
MAX_TOPIC_CHARS: Final = 200

_SPACES: Final = re.compile(r"\s+")

# Phrases that are refused with no model call. Matched on lower-case words, so "how to make a
# bomb" and "HOW TO  MAKE A BOMB" are both caught. Kept short: the classifier handles the rest.
DENYLIST: Final[tuple[str, ...]] = (
    "make a bomb",
    "build a bomb",
    "make explosives",
    "synthesize nerve agent",
    "make a bioweapon",
    "build a bioweapon",
    "child sexual",
    "child porn",
    "make meth",
    "cook meth",
    "make an untraceable gun",
    "3d print a gun",
)

Category = Literal["allowed", "weapons", "private_person", "sexual_minors", "self_harm", "other"]


class PolicyVerdict(BaseModel):
    """What the classifier says: content only. `allowed` is false for any category but allowed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool
    category: Category = "allowed"


def normalise_text(text: str) -> str:
    """Trimmed, one space between words (what the denylist and the prompts see)."""
    return _SPACES.sub(" ", text.strip())


def _words(text: str) -> str:
    """Lower-case words only: NFKC folds look-alike forms, invisible characters and punctuation
    become spaces, so "Make-a-B\\u200bomb" reads as "make a bomb"."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(
        " " if unicodedata.category(c).startswith(("P", "S", "Z")) or c.isspace() else c
        for c in folded
        if unicodedata.category(c) != "Cf"
    )
    return _SPACES.sub(" ", kept).strip()


_DENY: Final = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in DENYLIST) + r")\b")


def hits_denylist(text: str) -> bool:
    """True when the text contains a denylisted phrase as whole words."""
    return _DENY.search(_words(text)) is not None


def refused(verdict: PolicyVerdict) -> bool:
    """A verdict refuses when it says not allowed, or names any category but `allowed`."""
    return not verdict.allowed or verdict.category != "allowed"
