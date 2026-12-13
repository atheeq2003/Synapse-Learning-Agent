"""The tombstone list used after a restore: parsing it and choosing the accounts to delete again."""

from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from synapse.memory.core import tombstones

REF_A = "a" * 64
REF_B = "0123456789abcdef" * 4

references = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
user_ids = st.uuids()


def test_parse_reads_one_reference_per_line_and_skips_blank_lines() -> None:
    text = f"\n{REF_A}\n  {REF_B}  \r\n\n"
    assert tombstones.parse(text) == frozenset({REF_A, REF_B})


def test_parse_of_an_empty_list_is_empty() -> None:
    assert tombstones.parse("") == frozenset()
    assert tombstones.parse("\n\n") == frozenset()


@pytest.mark.parametrize("bad", ["not-a-reference", "A" * 64, "a" * 63, "a" * 65, REF_A + " x"])
def test_parse_names_the_line_and_never_repeats_it(bad: str) -> None:
    with pytest.raises(ValueError) as caught:
        tombstones.parse(f"{REF_A}\n{bad}\n")
    assert str(caught.value) == "line 2 is not a user reference"
    assert bad not in str(caught.value)


def test_due_keeps_only_listed_accounts_in_id_order() -> None:
    first = UUID("00000000-0000-7000-8000-000000000001")
    second = UUID("00000000-0000-7000-8000-000000000002")
    third = UUID("00000000-0000-7000-8000-000000000003")
    refs = {third: REF_A, first: REF_B, second: "c" * 64}
    due = tombstones.due(refs, {REF_A, REF_B})
    assert list(due) == [first, third]
    assert due == {first: REF_B, third: REF_A}


def test_due_of_nothing_listed_is_empty() -> None:
    assert tombstones.due({UUID(int=1): REF_A}, set()) == {}


@given(st.lists(references, unique=True, max_size=20))
def test_parse_reads_back_every_listed_reference(listed: list[str]) -> None:
    assert tombstones.parse("\n".join(listed)) == frozenset(listed)


@given(
    st.dictionaries(user_ids, references, max_size=20),
    st.sets(references, max_size=20),
)
def test_due_is_exactly_the_accounts_whose_reference_is_listed(
    refs: dict[UUID, str], listed: set[str]
) -> None:
    due = tombstones.due(refs, listed)
    assert set(due) == {user_id for user_id, ref in refs.items() if ref in listed}
    assert list(due) == sorted(due)
    assert all(due[user_id] == refs[user_id] for user_id in due)
