"""The normaliser's answer: one canonical name per meaning of a typed topic. Pure.

The names and descriptions are model content. They are the only text that becomes a concept name
(AD-4); the user's own words never do.
"""

from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

MIN_SENSES: Final = 1
MAX_SENSES: Final = 4


class Sense(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=200)

    @field_validator("name", "description", mode="before")
    @classmethod
    def _trimmed(cls, value: object) -> object:
        # Before the length checks, so a name of only spaces is too short, not empty.
        return " ".join(value.split()) if isinstance(value, str) else value


class TopicSenses(BaseModel):
    """1 sense: the topic is clear. 2 to 4: the user must pick one before a map is built."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    senses: list[Sense] = Field(min_length=MIN_SENSES, max_length=MAX_SENSES)

    @field_validator("senses")
    @classmethod
    def _distinct(cls, senses: list[Sense]) -> list[Sense]:
        names = [s.name.lower() for s in senses]
        if len(set(names)) != len(names):
            raise ValueError("senses must have different names")
        return senses

    @property
    def ambiguous(self) -> bool:
        return len(self.senses) > 1
