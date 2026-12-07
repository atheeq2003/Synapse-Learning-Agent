from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.memory.core.listing import (
    Activity,
    BadCursorError,
    clean_query,
    decode_cursor,
    encode_cursor,
    matches,
    merge_activity,
    page,
)

T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)


def cid(n: int) -> UUID:
    return UUID(int=n + 1)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def test_merge_keeps_the_newest_time_per_concept_newest_first() -> None:
    evidence = {cid(1): at(5), cid(2): at(1)}
    notes = {cid(1): at(2), cid(3): at(9)}
    assert merge_activity(evidence, notes) == [
        Activity(cid(3), at(9)),
        Activity(cid(1), at(5)),
        Activity(cid(2), at(1)),
    ]


def test_equal_times_are_ordered_by_concept_id() -> None:
    rows = merge_activity({cid(1): at(0), cid(2): at(0)})
    assert [r.concept_id for r in rows] == [cid(2), cid(1)]


def test_search_ignores_case_and_extra_spaces() -> None:
    query = clean_query("  Linear   ALGEBRA ")
    assert matches("Linear algebra basics", query)
    assert matches("linear  algebra", query)
    assert not matches("Algebra", query)
    assert matches("anything", clean_query(None))
    assert matches("anything", clean_query("   "))


def test_a_cursor_round_trips() -> None:
    row = Activity(cid(7), at(3))
    assert decode_cursor(encode_cursor(row)) == row


@pytest.mark.parametrize(
    "cursor",
    ["", "not-base64!", "bm90IGEgY3Vyc29y", encode_cursor(Activity(cid(1), at(0)))[:-3] + "x"],
)
def test_a_bad_cursor_is_refused(cursor: str) -> None:
    with pytest.raises(BadCursorError):
        decode_cursor(cursor)


def test_a_cursor_without_a_time_zone_is_refused() -> None:
    import base64

    raw = base64.urlsafe_b64encode(f"2026-12-07T12:00:00|{cid(1)}".encode()).decode()
    with pytest.raises(BadCursorError):
        decode_cursor(raw)


def test_the_last_page_has_no_cursor() -> None:
    rows = merge_activity({cid(n): at(n) for n in range(3)})
    first, last = page(rows, after=None, limit=2)
    assert first == rows[:2] and last == rows[1]
    second, none = page(rows, after=last, limit=2)
    assert second == rows[2:] and none is None
    assert page(rows, after=None, limit=3) == (rows, None)
    assert page([], after=None, limit=3) == ([], None)


@given(
    st.dictionaries(st.integers(0, 30), st.integers(0, 5), max_size=25),
    st.integers(1, 6),
)
def test_paging_visits_every_row_once_in_order(times: dict[int, int], limit: int) -> None:
    rows = merge_activity({cid(n): at(m) for n, m in times.items()})
    seen: list[Activity] = []
    after = None
    while True:
        chunk, after = page(rows, after=after, limit=limit)
        seen.extend(chunk)
        if after is None:
            break
        after = decode_cursor(encode_cursor(after))
    assert seen == rows
