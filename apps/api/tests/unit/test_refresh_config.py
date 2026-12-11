"""`config/refresh.yaml`: the shipped file loads, and a bad one is refused with a clear error."""

from pathlib import Path

import pytest

from synapse.learning import refresh_config
from synapse.learning.refresh_config import RefreshConfigError

VALID = {"config_version": 1, "mastery_below": 0.5}


def test_the_shipped_file_loads_with_an_exact_threshold() -> None:
    config = refresh_config.load()
    assert config.config_version >= 1
    assert config.threshold == 500_000


def test_the_threshold_is_exact_in_parts_per_million() -> None:
    assert refresh_config.parse({**VALID, "mastery_below": 0.35}).threshold == 350_000
    assert refresh_config.parse({**VALID, "mastery_below": 0}).threshold == 0


@pytest.mark.parametrize("value", [-0.1, 1.5])
def test_a_threshold_outside_zero_to_one_is_refused(value: float) -> None:
    with pytest.raises(RefreshConfigError, match=r"config/refresh\.yaml is wrong"):
        refresh_config.parse({**VALID, "mastery_below": value})


def test_an_unknown_key_is_refused() -> None:
    with pytest.raises(RefreshConfigError):
        refresh_config.parse({**VALID, "surprise": 1})


def test_a_missing_file_is_named_in_the_error(tmp_path: Path) -> None:
    with pytest.raises(RefreshConfigError, match=r"refresh\.yaml is missing or unreadable"):
        refresh_config.load(tmp_path / "refresh.yaml")
