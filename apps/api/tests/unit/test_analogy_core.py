"""Analogy blocks and the rule that hides the ones the learner found not helpful."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from hypothesis import given
from hypothesis import strategies as st

from synapse.tutor.core.analogy import MAX_BLOCKS, MAX_BODY_CHARS, find_blocks, remove_blocks
from synapse.tutor.core.history import Rating, Turn, unhelpful_blocks, without_unhelpful

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
MESSAGE = (
    "A loop repeats work.\n\n"
    "```analogy:record-player\nA loop is a record player.\n```\n\n"
    "```python\nfor i in range(3):\n    pass\n```\n\n"
    "~~~analogy:a2\nA loop is a washing machine cycle.\n~~~\n\n"
    "Try it."
)


def test_blocks_are_found_with_their_ids_and_text() -> None:
    blocks = find_blocks(MESSAGE)
    assert [(b.id, b.body) for b in blocks] == [
        ("record-player", "A loop is a record player."),
        ("a2", "A loop is a washing machine cycle."),
    ]


def test_removing_a_block_keeps_the_rest() -> None:
    kept = remove_blocks(MESSAGE, {"a2"})
    assert "washing machine" not in kept
    assert "record player" in kept
    assert "range(3)" in kept
    assert kept.endswith("Try it.")
    assert "\n\n\n" not in kept


def test_nothing_to_remove_gives_the_text_back() -> None:
    assert remove_blocks(MESSAGE, set()) == MESSAGE
    assert remove_blocks(MESSAGE, {"nope"}) == MESSAGE


def test_a_block_that_is_never_closed_is_plain_text() -> None:
    text = "Intro\n```analogy:a1\nno end"
    assert find_blocks(text) == ()
    assert remove_blocks(text, {"a1"}) == text


def test_a_marker_inside_a_code_block_is_not_an_analogy() -> None:
    text = "````\n```analogy:a1\nhello\n```\n````"
    assert find_blocks(text) == ()


def test_a_bad_id_or_an_oversized_body_is_not_an_analogy() -> None:
    for info in ("analogy:", "analogy:A1", "analogy:" + "x" * 25, "analogy:a b", "analogy"):
        assert find_blocks(f"```{info}\nbody\n```") == (), info
    big = "```analogy:a1\n" + "x" * (MAX_BODY_CHARS + 1) + "\n```"
    assert find_blocks(big) == ()


def test_only_the_first_blocks_count() -> None:
    text = "\n".join(f"```analogy:a{n}\nx\n```" for n in range(MAX_BLOCKS + 5))
    assert len(find_blocks(text)) == MAX_BLOCKS


def test_a_repeated_id_is_removed_everywhere() -> None:
    text = "```analogy:a1\none\n```\ntext\n```analogy:a1\ntwo\n```"
    assert [b.id for b in find_blocks(text)] == ["a1", "a1"]
    assert remove_blocks(text, {"a1"}) == "text"


@given(st.text(max_size=400), st.sets(st.sampled_from(["a1", "a2", "x"])))
def test_any_text_is_safe(text: str, ids: set[str]) -> None:
    find_blocks(text)
    assert isinstance(remove_blocks(text, ids), str)


@given(st.lists(st.sampled_from(["```", "~~~", "```analogy:a1", "a", "", "````", "~~~analogy:a2"])))
def test_fence_soup_is_safe(lines: list[str]) -> None:
    text = "\n".join(lines)
    for block in find_blocks(text):
        assert block.first_line < block.last_line
    remove_blocks(text, {"a1", "a2"})


def rating(message_id: UUID, block: str | None, helpful: bool, minutes: int) -> Rating:
    return Rating(message_id, block, helpful, NOW + timedelta(minutes=minutes))


def test_the_newest_rating_of_a_block_wins() -> None:
    m = uuid4()
    assert unhelpful_blocks([rating(m, "a1", False, 1), rating(m, "a1", True, 2)]) == {}
    assert unhelpful_blocks([rating(m, "a1", True, 1), rating(m, "a1", False, 2)]) == {
        m: frozenset({"a1"})
    }
    # The order of the list does not matter; the time does. Equal times: the later item wins.
    assert unhelpful_blocks([rating(m, "a1", True, 2), rating(m, "a1", False, 1)]) == {}
    assert unhelpful_blocks([rating(m, "a1", True, 1), rating(m, "a1", False, 1)]) == {
        m: frozenset({"a1"})
    }


def test_a_whole_message_rating_and_other_blocks_do_not_interfere() -> None:
    m, other = uuid4(), uuid4()
    ratings = [
        rating(m, None, False, 1),
        rating(m, "a1", False, 1),
        rating(m, "a2", True, 1),
        rating(other, "a1", True, 1),
    ]
    assert unhelpful_blocks(ratings) == {m: frozenset({"a1"})}


def test_only_the_rated_message_loses_its_block() -> None:
    m, other = uuid4(), uuid4()
    turns = [Turn("user", "hi"), Turn("assistant", MESSAGE, m), Turn("assistant", MESSAGE, other)]
    out = without_unhelpful(turns, {m: frozenset({"record-player"})})
    assert "record player" not in out[1].content
    assert "washing machine" in out[1].content
    assert out[2].content == MESSAGE
    assert out[0] == turns[0]


def test_a_tutor_message_of_only_hidden_blocks_is_left_out() -> None:
    m = uuid4()
    only = "```analogy:record-player\nA record player.\n```"
    turns = [Turn("user", "hi"), Turn("assistant", only, m)]
    out = without_unhelpful(turns, {m: frozenset({"record-player"})})
    assert out == [turns[0]]


def test_the_prompt_asks_for_the_marker_the_parser_reads() -> None:
    from pathlib import Path

    import synapse.prompts

    text = (Path(synapse.prompts.__file__).parent / "tutor_reply" / "v3.md").read_text("utf-8")
    assert "```analogy:ID" in text
    assert find_blocks("```analogy:record-player\nx\n```")[0].id == "record-player"
