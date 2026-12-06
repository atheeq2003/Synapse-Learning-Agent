from synapse.learning.core.knowledge import merged_stored


def test_the_surviving_row_wins_over_any_older_row() -> None:
    assert merged_stored(("unknown", 1), [("known", 9)]) == "unknown"


def test_the_newest_older_row_wins_when_there_is_no_own_row() -> None:
    assert merged_stored(None, [("known", 1), ("unknown", 2)]) == "unknown"
    assert merged_stored(None, [("unknown", 1), ("known", 2)]) == "known"


def test_no_rows_means_nothing_stored() -> None:
    assert merged_stored(None, []) is None
