"""`config/agents.yaml`: the shipped limits load, and a wrong file stops startup with one line."""

from pathlib import Path

import pytest

from synapse.agents.config import load_agents_config
from synapse.agents.core.limits import SPECIALISTS, AgentLimits
from synapse.agents.errors import AgentsConfigError
from synapse.http.app import create_app

GOOD = """
run:
  max_cost_musd: 9
  deadline_seconds: 30
  max_runs_per_day: 2
specialists:
  map: { max_steps: 1, max_tool_calls: 2, max_result_chars: 3 }
  tutor: { max_steps: 4, max_tool_calls: 5, max_result_chars: 6 }
  planner: { max_steps: 7, max_tool_calls: 8, max_result_chars: 9 }
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "agents.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_file_sets_limits_for_every_specialist_and_a_run() -> None:
    limits = load_agents_config()
    assert isinstance(limits, AgentLimits)
    assert set(limits.specialists) == set(SPECIALISTS)
    assert limits.run.max_cost_musd > 0
    assert limits.run.deadline_seconds > 0
    assert limits.run.max_runs_per_day > 0
    for name in SPECIALISTS:
        specialist = limits.for_specialist(name)
        assert specialist.max_steps > 0
        assert specialist.max_tool_calls > 0
        assert specialist.max_result_chars > 0


def test_a_file_is_read_into_the_limits(tmp_path: Path) -> None:
    limits = load_agents_config(write(tmp_path, GOOD))
    assert (limits.run.max_cost_musd, limits.run.deadline_seconds, limits.run.max_runs_per_day) == (
        9,
        30,
        2,
    )
    assert limits.for_specialist("tutor").max_tool_calls == 5
    assert limits.for_specialist("planner").max_result_chars == 9


@pytest.mark.parametrize(
    "text",
    [
        GOOD.replace("  planner: { max_steps: 7, max_tool_calls: 8, max_result_chars: 9 }\n", ""),
        GOOD.replace("max_steps: 4", "max_steps: 0"),
        GOOD.replace("max_cost_musd: 9", "max_cost_musd: -1"),
        GOOD.replace("max_runs_per_day: 2", "max_runs_per_day: 2.5"),
        GOOD + "extra: 1\n",
        GOOD.replace("tutor:", "critic:"),
        "not: [valid",
        "",
        "- just\n- a list\n",
    ],
)
def test_a_wrong_file_stops_startup_with_one_line(tmp_path: Path, text: str) -> None:
    with pytest.raises(AgentsConfigError) as raised:
        load_agents_config(write(tmp_path, text))
    message = str(raised.value)
    assert message
    assert "\n" not in message


def test_the_message_names_the_place_and_never_a_value(tmp_path: Path) -> None:
    with pytest.raises(AgentsConfigError, match=r"run\.max_cost_musd") as raised:
        load_agents_config(write(tmp_path, GOOD.replace("max_cost_musd: 9", "max_cost_musd: -7")))
    assert "-7" not in str(raised.value)


def test_a_missing_file_names_the_file(tmp_path: Path) -> None:
    with pytest.raises(AgentsConfigError, match=r"nope\.yaml"):
        load_agents_config(tmp_path / "nope.yaml")


def test_a_bad_agents_file_stops_the_api_at_startup(
    env: pytest.MonkeyPatch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    import synapse.agents.config as agents_config

    monkeypatch.setattr(agents_config, "DEFAULT_FILE", write(tmp_path, "run: 1\n"))
    with pytest.raises(AgentsConfigError), TestClient(create_app()):
        pass
