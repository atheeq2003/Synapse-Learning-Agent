"""The relate callout's link rules and the data block the tutor prompt reads. Pure functions."""

from uuid import UUID, uuid4

from hypothesis import given
from hypothesis import strategies as st

from synapse.tutor.core.events import MsgRelate, frame
from synapse.tutor.core.relate import Link, link_of, prompt_block

ANCHOR = uuid4()
MESSAGE = uuid4()


def link(
    kind: str | None = "relate", dismissed: frozenset[UUID] = frozenset(), **changes: object
) -> Link | None:
    fields: dict[str, object] = {
        "kind": kind,
        "anchor_concept_id": ANCHOR,
        "source_message_id": MESSAGE,
        "bridge_text": "Like X, except Y.",
        "dismissed": dismissed,
    }
    fields.update(changes)
    return link_of(**fields)  # type: ignore[arg-type]


def test_a_relate_plan_with_its_parts_is_a_link() -> None:
    assert link() == Link(ANCHOR, MESSAGE, "Like X, except Y.")


def test_a_plain_plan_or_a_plan_without_its_parts_is_no_link() -> None:
    assert link(kind="plain") is None
    assert link(kind=None) is None
    assert link(anchor_concept_id=None) is None
    assert link(source_message_id=None) is None
    assert link(bridge_text=None) is None


def test_an_anchor_called_not_helpful_is_never_a_link_again() -> None:
    assert link(dismissed=frozenset({ANCHOR})) is None
    assert link(dismissed=frozenset({uuid4()})) == Link(ANCHOR, MESSAGE, "Like X, except Y.")


def test_the_prompt_block_holds_the_name_and_the_draft_only() -> None:
    assert prompt_block("Loops", "Like loops, except...") == (
        "Familiar concept: Loops\nDraft bridge: Like loops, except..."
    )


def test_the_relate_event_frame_names_the_anchor_and_its_message() -> None:
    event = MsgRelate(message_id=ANCHOR, anchor_concept_id=ANCHOR, anchor_message_id=MESSAGE)
    text = frame(event)
    assert text.startswith("event: msg.relate\n")
    assert f'"anchor_message_id": "{MESSAGE}"' in text


@given(st.text(max_size=200))
def test_the_prompt_block_is_a_function_of_its_two_texts(text: str) -> None:
    block = prompt_block(text, text)
    assert block.startswith("Familiar concept: ") and block.endswith(f"Draft bridge: {text}")
