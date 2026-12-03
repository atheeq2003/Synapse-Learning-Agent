from pathlib import Path

import pytest

from synapse.budget.config import load_budget_config
from synapse.budget.errors import BudgetConfigError, BudgetExceededError

GOOD = """
plans:
  free: { monthly_micro_usd: 500000 }
  instance: { monthly_micro_usd: 9 }
reservation: { output_cap_tokens: 100, seconds: 60, chars_per_token: 4 }
breaker: { daily_micro_usd: 7 }
new_maps_per_day: 2
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "budgets.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_file_loads_with_a_half_dollar_free_plan() -> None:
    config = load_budget_config()
    assert config.limit("free") == 500_000
    assert config.knobs.output_cap_tokens > 0


def test_a_file_is_read(tmp_path: Path) -> None:
    config = load_budget_config(write(tmp_path, GOOD))
    assert config.limit("instance") == 9
    assert config.breaker_daily_micro_usd == 7
    assert config.new_maps_per_day == 2
    assert config.knobs.chars_per_token == 4


def test_the_shipped_file_sets_ten_dollars_a_day_and_three_new_maps() -> None:
    config = load_budget_config()
    assert config.breaker_daily_micro_usd == 10_000_000
    assert config.new_maps_per_day == 3


@pytest.mark.parametrize(
    "text",
    [
        "plans: {}\nreservation: { output_cap_tokens: 1, seconds: 1, chars_per_token: 1 }",
        GOOD.replace("seconds: 60", "seconds: 0"),
        GOOD + "extra: 1",
        "not: [valid",
    ],
)
def test_a_wrong_file_stops_startup_with_one_line(tmp_path: Path, text: str) -> None:
    with pytest.raises(BudgetConfigError):
        load_budget_config(write(tmp_path, text))


def test_a_missing_file_names_the_file(tmp_path: Path) -> None:
    with pytest.raises(BudgetConfigError, match=r"nope.yaml"):
        load_budget_config(tmp_path / "nope.yaml")


def test_the_refusal_names_the_reset_date() -> None:
    from datetime import date

    error = BudgetExceededError(date(2027, 1, 1))
    assert "2027-01-01" in error.detail
    assert str(error) == error.detail
    assert BudgetExceededError.detail == "This month's budget is used up."
