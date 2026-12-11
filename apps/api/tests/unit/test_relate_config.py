"""`config/relate.yaml` is read and checked when it loads."""

from pathlib import Path

import pytest

from synapse.tutor import config
from synapse.tutor.config import RelateConfigError

GOOD = {
    "config_version": 2,
    "similarity_threshold": 0.7,
    "embedding_neighbours": 10,
    "min_learned": 3,
    "judge_threshold": 0.7,
    "judge_retries": 2,
    "recursion_limit": 25,
    "lease_seconds": 300,
}


def test_the_shipped_file_loads() -> None:
    loaded = config.load()
    assert 0.0 <= loaded.similarity_threshold <= 1.0
    assert loaded.min_learned >= 0 and loaded.embedding_neighbours >= 1


def test_a_good_file_parses() -> None:
    assert config.parse(GOOD).similarity_threshold == 0.7


@pytest.mark.parametrize(
    "change",
    [
        {"similarity_threshold": 1.2},
        {"similarity_threshold": -0.1},
        {"embedding_neighbours": 0},
        {"min_learned": -1},
        {"unexpected": True},
        {"judge_threshold": 1.5},
        {"judge_retries": 3},
        {"recursion_limit": 4},
        {"lease_seconds": 10},
    ],
)
def test_a_bad_value_is_refused(change: dict[str, object]) -> None:
    with pytest.raises(RelateConfigError):
        config.parse({**GOOD, **change})


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RelateConfigError):
        config.load(tmp_path / "relate.yaml")
