"""Events of a tutor reply stream. Every event carries `v: 1` and the id of the reply."""

import json
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

EVENT_VERSION: Final = 1


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = EVENT_VERSION
    message_id: UUID  # the assistant message this stream writes; a retry keeps it


class MsgStart(_Event):
    type: Literal["msg.start"] = "msg.start"
    thread_id: UUID
    learner_message_id: UUID


class MsgRelate(_Event):
    """The reply builds on a familiar concept: the id of the concept and of the message it was
    learned in (the learner's own). Sent once, after `msg.start` and before the text."""

    type: Literal["msg.relate"] = "msg.relate"
    anchor_concept_id: UUID
    anchor_message_id: UUID


class MsgDelta(_Event):
    type: Literal["msg.delta"] = "msg.delta"
    text: str


class MsgDone(_Event):
    """The text is stored; the learner may send the next message."""

    type: Literal["msg.done"] = "msg.done"


class MsgError(_Event):
    """The reply stopped. What arrived is stored with status `failed`; send a retry for it."""

    type: Literal["msg.error"] = "msg.error"
    code: Literal["provider_error", "tutor_failed", "cancelled", "store_failed"]


EVENT_MODELS: Final = (MsgStart, MsgRelate, MsgDelta, MsgDone, MsgError)
TutorEvent = MsgStart | MsgRelate | MsgDelta | MsgDone | MsgError


def frame(event: TutorEvent) -> str:
    """One SSE frame: `event: <type>` and one line of JSON."""
    return f"event: {event.type}\ndata: {json.dumps(event.model_dump(mode='json'))}\n\n"
