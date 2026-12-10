"""`config/mastery.yaml`: the committed file loads, and a wrong file names its problem."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from synapse.learning import config as mastery_config
from synapse.learning.core.mastery import SCALE, SIGNALS

GOOD: dict[str, Any] = {
    "config_version": 1,
    "fsrs_version": "6.3",
    "weights": dict.fromkeys(SIGNALS, 0.5),
    "difficulty": {"easy": 0.8, "medium": 1.0, "hard": 1.2},
}


def test_the_committed_file_loads_with_its_label() -> None:
    rules = mastery_config.current()
    assert rules.version == "1+fsrs-6.3"
    assert rules.weights["verification"] == 600_000
    assert rules.difficulty == {"easy": 800_000, "medium": SCALE, "hard": 1_200_000}


def test_decimals_convert_exactly_to_parts_per_million() -> None:
    rules = mastery_config.parse({**GOOD, "weights": {**GOOD["weights"], "probe": 0.123456}})
    assert rules.weights["probe"] == 123_456


@pytest.mark.parametrize(
    "change",
    [
        {"weights": {k: v for k, v in GOOD["weights"].items() if k != "probe"}},
        {"weights": {**GOOD["weights"], "vibes": 0.5}},
        {"weights": {**GOOD["weights"], "probe": 1.5}},
        {"weights": {**GOOD["weights"], "probe": 0.1234567}},
        {"difficulty": {"easy": 0.8, "medium": 1.0}},
        {"config_version": 0},
        {"fsrs_version": ""},
        {"surprise": True},
    ],
)
def test_a_wrong_file_is_refused_with_a_message(change: dict[str, Any]) -> None:
    with pytest.raises(mastery_config.MasteryConfigError, match=r"config/mastery\.yaml is wrong"):
        mastery_config.parse({**GOOD, **change})


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(mastery_config.MasteryConfigError, match="missing or unreadable"):
        mastery_config.load(tmp_path / "mastery.yaml")


def test_a_file_on_disk_parses(tmp_path: Path) -> None:
    target = tmp_path / "mastery.yaml"
    target.write_text(yaml.safe_dump(GOOD), encoding="utf-8")
    assert mastery_config.load(target).version == "1+fsrs-6.3"


def test_a_scheduler_version_other_than_the_installed_one_is_refused() -> None:
    with pytest.raises(mastery_config.MasteryConfigError, match=r"fsrs_version is 5\.0"):
        mastery_config.parse({**GOOD, "fsrs_version": "5.0"})
