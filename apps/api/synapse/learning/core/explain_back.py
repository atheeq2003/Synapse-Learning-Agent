"""Explain it back: what counts as an answer, and which rubric the grader checks it against.

Pure: no clock, no database, no model. The grader itself and the verdict are in
`learning.core.grading`; this module decides only whether the text is worth sending and which
key points it is graded on.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Literal

from synapse.learning.core.grading import MAX_ANSWER_CHARS, MAX_POINTS

MIN_WORDS: Final = 2
Refusal = Literal["empty", "one_word", "too_long"]


def word_count(text: str) -> int:
    """Words as the learner sees them: runs of non-blank characters."""
    return len(text.split())


def refusal(text: str) -> Refusal | None:
    """Why the text is not sent to the grader, or None when it may be sent. A refused answer costs
    no model call and is never stored."""
    if len(text) > MAX_ANSWER_CHARS:
        return "too_long"
    words = word_count(text)
    if words == 0:
        return "empty"
    if words < MIN_WORDS:
        return "one_word"
    return None


def in_rubric_order(rubric: Sequence[Mapping[str, str]], graded: Iterable[str]) -> list[str]:
    """The graded key point ids in rubric order. A point the rubric no longer has (or one it has
    not been graded on yet) is left out, so a replayed grade never raises."""
    wanted = set(graded)
    return [point["key_point_id"] for point in rubric if point["key_point_id"] in wanted]


def rubric_points(rubrics: Iterable[Iterable[Mapping[str, str]]]) -> list[dict[str, str]]:
    """The key points to grade against: every point of the concept's checked free-text rubrics,
    each key point once (the first text seen wins), sorted by key point id, at most `MAX_POINTS`.
    An empty list means the concept has nothing to check an explanation against yet."""
    seen: dict[str, str] = {}
    for rubric in rubrics:
        for point in rubric:
            seen.setdefault(point["key_point_id"], point["text"])
    return [{"key_point_id": key, "text": seen[key]} for key in sorted(seen)][:MAX_POINTS]
