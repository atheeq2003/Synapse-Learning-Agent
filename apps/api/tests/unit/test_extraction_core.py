"""Memory extraction rules: the output model, cleaning, the transcript and the retry delay."""

from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from synapse.learning.core.knowledge import Book, Evidence, advance
from synapse.memory.core import extraction as rules
from synapse.memory.core.extraction import Extraction, MemoryNote, Turn
from synapse.platform.llm.schema_guard import forbidden_fields

EXTRACTION = UUID("00000000-0000-0000-0000-0000000000e1")


def note(text: str, kind: str = "learned_where") -> MemoryNote:
    return MemoryNote(kind=kind, text=text)


def test_the_output_model_has_no_field_for_state_and_refuses_extra_keys() -> None:
    assert forbidden_fields(Extraction) == []
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": [], "signals": [], "known": ["loops"]})
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": [{"kind": "learned_where", "text": "x", "x": 1}]})
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": [{"kind": "mastered", "text": "x"}], "signals": []})
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": [], "signals": [{"signal": "passed"}]})


def test_too_many_notes_or_signals_are_refused() -> None:
    many = [{"kind": "learned_where", "text": f"n{i}"} for i in range(rules.MAX_NOTES + 1)]
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": many, "signals": []})
    signals = [{"signal": "understood"}] * (rules.MAX_SIGNALS + 1)
    with pytest.raises(ValidationError):
        Extraction.model_validate({"notes": [], "signals": signals})


def test_notes_are_tidied_capped_and_deduplicated_in_order() -> None:
    long = "word " * 100
    cleaned = rules.clean_notes(
        [
            note("  Got it   from a worked\nexample. "),
            note("got it from a worked example."),
            note("   "),
            note(long),
            note("got it from a worked example.", "analogy_worked"),
        ]
    )
    assert [(n.kind, n.text) for n in cleaned[:1]] == [
        ("learned_where", "Got it from a worked example.")
    ]
    assert len(cleaned) == 3
    assert len(cleaned[1].text) <= rules.MAX_NOTE_CHARS
    assert cleaned[2].kind == "analogy_worked"


def test_a_note_key_is_stable_and_differs_by_extraction_and_content() -> None:
    first = rules.note_key(EXTRACTION, note("Same words."))
    assert first == rules.note_key(EXTRACTION, note("same WORDS."))
    assert first != rules.note_key(EXTRACTION, note("Other words."))
    assert first != rules.note_key(UUID(int=7), note("Same words."))
    assert rules.signal_key(EXTRACTION, 0) != rules.signal_key(EXTRACTION, 1)


def test_a_transcript_needs_a_learner_turn() -> None:
    assert rules.transcript([]) == ""
    assert rules.transcript([Turn("assistant", "Hello there")]) == ""
    assert rules.transcript([Turn("user", "  "), Turn("assistant", "Hi")]) == ""


def test_a_transcript_labels_turns_and_keeps_the_newest_when_long() -> None:
    assert rules.transcript([Turn("user", "What is a loop?"), Turn("assistant", "Repeats.")]) == (
        "learner: What is a loop?\ntutor: Repeats."
    )
    turns = [
        Turn("user" if i % 2 == 0 else "assistant", f"turn {i} " + "x" * 900) for i in range(40)
    ]
    text = rules.transcript(turns)
    assert len(text) <= rules.MAX_TRANSCRIPT_CHARS + rules.MAX_TURN_CHARS
    assert "turn 39 " in text
    assert "turn 0 " not in text


def test_the_retry_delay_grows_and_stops_at_the_cap() -> None:
    delays = [rules.retry_delay_seconds(n) for n in range(2, 12)]
    assert delays[0] == rules.RETRY_BASE_SECONDS
    assert delays == sorted(delays)
    assert delays[-1] == rules.RETRY_MAX_SECONDS


@given(st.lists(st.booleans(), max_size=8), st.booleans())
def test_a_chat_signal_never_changes_the_knowledge(passes: list[bool], signal: bool) -> None:
    concept = UUID(int=1)
    book = Book()
    event = Evidence(seq=len(passes) + 1, concept_id=concept, kind="chat_signal", passed=signal)
    assert advance(book, event, {concept: [UUID(int=2)]}, {}) == book


def test_a_signal_key_names_its_extraction_and_no_other_key_does() -> None:
    extraction_id = UUID(int=7)
    assert rules.extraction_of_signal_key(rules.signal_key(extraction_id, 2)) == extraction_id
    for other in ("answer:abc", "extract:not-a-uuid:signal:0", f"extract:{extraction_id}:note:1"):
        assert rules.extraction_of_signal_key(other) is None
