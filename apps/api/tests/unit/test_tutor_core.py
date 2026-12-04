"""The tutor's pure parts: the history the prompt sees and the stream events."""

import json
from uuid import uuid4

from synapse.tutor.core import history
from synapse.tutor.core.events import MsgDelta, MsgDone, MsgError, frame


def test_history_is_oldest_first_with_who_said_it() -> None:
    text = history.render_history(
        [history.Turn("user", "What is a limit?"), history.Turn("assistant", "A value approached.")]
    )
    assert text == "Learner: What is a limit?\n\nTutor: A value approached."


def test_a_long_history_keeps_the_newest_turns() -> None:
    turns = [history.Turn("user", f"{n} " + "x" * 5000) for n in range(10)]
    lines = history.render_history(turns).split("\n\n")
    assert lines[-1].startswith("Learner: 9 ")
    assert len(lines) < 10
    assert sum(len(line) for line in lines) <= history.MAX_HISTORY_CHARS + 6000


def test_at_most_twenty_turns_go_in() -> None:
    turns = [history.Turn("user", f"m{n}") for n in range(30)]
    assert len(history.render_history(turns).split("\n\n")) == history.MAX_HISTORY_MESSAGES


def test_frames_are_one_line_of_json_with_a_version() -> None:
    message_id = uuid4()
    for event in (
        MsgDelta(message_id=message_id, text="two\nlines"),
        MsgDone(message_id=message_id),
        MsgError(message_id=message_id, code="provider_error"),
    ):
        head, data, blank = frame(event).split("\n", 2)
        assert head == f"event: {event.type}"
        body = json.loads(data.removeprefix("data: "))
        assert body["v"] == 1 and body["type"] == event.type
        assert blank == "\n"
