"""The tutor specialist's proposal: its shape and the fixed refusal texts. Pure: no database, no
model, no clock.

The model answers with one JSON object: the reply (markdown, analogy blocks as the tutor reply has
them) and at most one checked question id. The proposal is parsed here; whether the question is a
checked multiple-choice question of the concept is checked by the specialist against
`learning.service`, because only that module knows the bank.
"""

from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_REPLY_CHARS: Final = 4000

RefusalReason = Literal["concept", "schema", "question", "busy"]

REFUSAL_TEXT: Final[dict[RefusalReason, str]] = {
    "concept": "This run is not about a concept, so there is no thread to reply in.",
    "schema": "The tutor's reply could not be read, so nothing was stored. Ask again.",
    "question": "The question the reply asked is not a checked question of this concept, so "
    "nothing was stored. Ask again.",
    "busy": "A reply is still being written in this thread. Wait for it, then ask again.",
}


class TutorProposal(BaseModel):
    """The model's one answer. `question_id` is the checked question the reply asks, or None."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reply: str = Field(min_length=1, max_length=MAX_REPLY_CHARS)
    question_id: UUID | None = None


def parse(answer: str) -> TutorProposal | None:
    """The proposal, or None when the answer is not one JSON object of the expected shape. A reply
    that is only whitespace is not a proposal."""
    try:
        proposal = TutorProposal.model_validate_json(answer)
    except ValidationError:
        return None
    if not proposal.reply.strip():
        return None
    return proposal


def reply_text(proposal: TutorProposal) -> str:
    """The text the thread stores: the reply with its outer whitespace removed."""
    return proposal.reply.strip()
