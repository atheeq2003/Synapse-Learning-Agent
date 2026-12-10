"""The quick check's pure rules: size, levels, difficulty, the seed, the position and completion."""

from uuid import UUID

import pytest

from synapse.learning.core import quick_check
from synapse.learning.core.questions import LEVELS

CHECK = UUID("00000000-0000-4000-8000-000000000042")


def test_a_check_asks_between_three_and_five_questions() -> None:
    assert [n for n in range(0, 8) if quick_check.ready(n)] == [3, 4, 5]


def test_the_default_check_is_four_questions_over_all_three_levels() -> None:
    assert quick_check.COUNT == 4
    assert sum(quick_check.LEVEL_MIX.values()) == quick_check.COUNT
    assert set(quick_check.LEVEL_MIX) == set(LEVELS)
    assert all(share > 0 for share in quick_check.LEVEL_MIX.values())


@pytest.mark.parametrize(
    ("level", "difficulty"),
    [("recall", "easy"), ("apply", "medium"), ("transfer", "hard")],
)
def test_each_level_sets_its_difficulty(level: str, difficulty: str) -> None:
    assert quick_check.difficulty_for(level) == difficulty


def test_an_unknown_level_is_refused() -> None:
    with pytest.raises(KeyError):
        quick_check.difficulty_for("guess")


def test_the_seed_is_repeatable_and_differs_between_checks() -> None:
    other = UUID("00000000-0000-4000-8000-000000000043")
    assert quick_check.seed_for(CHECK) == quick_check.seed_for(CHECK)
    assert quick_check.seed_for(CHECK) != quick_check.seed_for(other)
    assert 0 <= quick_check.seed_for(CHECK) < 2**32


@pytest.mark.parametrize(
    ("answered", "total", "shown"),
    [(0, 4, 1), (1, 4, 2), (3, 4, 4), (4, 4, 4), (0, 0, 0)],
)
def test_the_position_is_the_question_shown_next(answered: int, total: int, shown: int) -> None:
    assert quick_check.position(answered, total) == shown


def test_a_check_is_complete_only_when_every_question_is_graded() -> None:
    assert quick_check.is_complete([True, False, True, False])
    assert not quick_check.is_complete([True, None, True, False])
    assert quick_check.is_complete([])


def test_a_state_change_is_detected() -> None:
    assert quick_check.state_changed("learning", "learned")
    assert not quick_check.state_changed("learned", "learned")
