from synapse.tutor.core.notes import MAX_NOTE_CHARS, MAX_NOTES, NO_NOTES, Note, build_notes


def test_each_note_is_one_labelled_line_in_the_given_order() -> None:
    text = build_notes(
        [
            Note("analogy_worked", "Water in pipes  for\ncurrent"),
            Note("misconception", "Adds slopes"),
            Note("learned_where", "In a night class"),
        ]
    )
    assert text.splitlines() == [
        "- An analogy that worked: Water in pipes for current",
        "- A misconception they had: Adds slopes",
        "- Where they learned it: In a night class",
    ]


def test_no_notes_says_so() -> None:
    assert build_notes([]) == NO_NOTES


def test_unknown_kinds_and_empty_texts_are_skipped() -> None:
    assert build_notes([Note("rating", "helpful"), Note("misconception", "   ")]) == NO_NOTES


def test_notes_are_capped_in_number_and_length() -> None:
    text = build_notes([Note("misconception", "x" * (MAX_NOTE_CHARS + 50))] * (MAX_NOTES + 3))
    lines = text.splitlines()
    assert len(lines) == MAX_NOTES
    assert all(line.endswith("x" * MAX_NOTE_CHARS) for line in lines)
    assert all(len(line) == len("- A misconception they had: ") + MAX_NOTE_CHARS for line in lines)
