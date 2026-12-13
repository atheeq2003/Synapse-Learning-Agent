"""The live-eval job's wiring: when it runs, where its key comes from, and that the runner works end
to end on the fixture provider. Offline: no network, no key."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.evals import live_eval
from tests.evals.live_eval import main

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "live-evals.yml"


def _workflow() -> Any:
    return yaml.safe_load(WORKFLOW.read_text("utf-8"))


def _triggers() -> Any:
    # PyYAML reads the bare key `on` as the boolean True.
    data = _workflow()
    return data.get("on", data.get(True))


def test_a_pull_request_that_touches_a_prompt_or_the_model_config_runs_it() -> None:
    pr = _triggers()["pull_request"]
    assert "apps/api/synapse/prompts/**" in pr["paths"]
    assert "config/llm.yaml" in pr["paths"]


def test_the_nightly_schedule_and_a_manual_run_exist() -> None:
    triggers = _triggers()
    assert triggers["schedule"][0]["cron"]
    assert "workflow_dispatch" in triggers


def test_the_job_skips_pull_requests_from_forks() -> None:
    job = _workflow()["jobs"]["live-evals"]
    assert "github.event.pull_request.head.repo.full_name == github.repository" in job["if"]


def test_the_key_comes_from_the_ci_secret_and_nowhere_else() -> None:
    text = WORKFLOW.read_text("utf-8")
    assert "ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}" in text
    assert "LLM_PROVIDER:" not in text  # the live job never sets the fixture provider


def test_every_step_that_needs_the_key_is_skipped_without_it() -> None:
    job = _workflow()["jobs"]["live-evals"]
    assert job["env"]["HAS_MODEL_KEY"] == "${{ secrets.ANTHROPIC_API_KEY != '' }}"
    notice, *rest = job["steps"]
    assert notice["if"] == "env.HAS_MODEL_KEY != 'true'"
    assert "::warning::" in notice["run"]
    for step in rest:
        if step.get("with", {}).get("name") != "live-eval-report":
            assert "env.HAS_MODEL_KEY == 'true'" in step["if"], step


def test_no_key_shaped_literal_is_committed_anywhere_in_the_eval_files() -> None:
    pattern = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")
    paths = [WORKFLOW, *(ROOT / "apps" / "api" / "tests" / "evals").glob("*.py")]
    paths += [ROOT / "evals" / "live" / "README.md", ROOT / "evals" / "live" / "baseline.json"]
    for path in paths:
        assert not pattern.search(path.read_text("utf-8")), path.name


def test_the_job_uploads_the_report_on_every_outcome() -> None:
    steps = _workflow()["jobs"]["live-evals"]["steps"]
    upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact"))
    assert upload["if"] == "always()"
    assert upload["with"]["name"] == "live-eval-report"


def test_the_runner_refuses_to_start_without_a_key(env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env.delenv("ANTHROPIC_API_KEY", raising=False)
    env.delenv("LLM_PROVIDER", raising=False)
    assert main(["--out-dir", str(tmp_path)]) == 2
    assert not (tmp_path / live_eval.REPORT_FILE).exists()


def test_the_runner_on_the_fixture_provider_writes_a_report_and_passes(
    env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The committed baseline has no topics, so every topic is pending and the run passes.
    env.setenv("LLM_PROVIDER", "fixture")
    assert main(["--out-dir", str(tmp_path)]) == 0
    report = (tmp_path / live_eval.REPORT_FILE).read_text("utf-8")
    assert "`map_prerequisites@v1`" in report
    assert "fixture" in report
    assert "pending" in report
    result = (tmp_path / live_eval.RESULT_FILE).read_text("utf-8")
    assert '"passed": true' in result
