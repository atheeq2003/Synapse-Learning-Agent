"""The live-eval regression rule, and the runner's baseline and report helpers. Offline: no network,
no key. The live path itself runs in CI and nightly."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from synapse.platform.llm.prompts import DEFAULT_ROOT, PromptStore
from tests.evals.live_eval import (
    LIVE_ROOT,
    current_map_prompt,
    load_baseline,
    render,
    result_json,
    write_baseline,
)
from tests.evals.regression import METRICS, Baseline, Sample, baseline_from, judge

TOPICS = ("rnn", "sql-joins")
STORED = {m: 0.80 for m in METRICS}


def sample(recall: float = 0.80, precision: float = 0.80, order: float = 0.80) -> Sample:
    return Sample(essential_recall=recall, node_precision=precision, order_correctness=order)


def baseline(topics: dict[str, dict[str, float]] | None = None) -> Baseline:
    return Baseline(
        prompt_id="map_prerequisites@v1",
        model="claude-sonnet-5-5",
        recorded_on="2026-12-13",
        tolerance=0.05,
        topics=topics if topics is not None else {"rnn": dict(STORED), "sql-joins": dict(STORED)},
    )


def three(**kwargs: float) -> list[Sample]:
    return [sample(**kwargs) for _ in range(3)]


def test_means_at_the_baseline_pass() -> None:
    verdict = judge(baseline(), {t: three() for t in TOPICS}, TOPICS)
    assert verdict.passed
    assert [t.status for t in verdict.topics] == ["ok", "ok"]


def test_improvement_passes() -> None:
    verdict = judge(baseline(), {t: three(recall=0.99, precision=0.9) for t in TOPICS}, TOPICS)
    assert verdict.passed


def test_drop_of_exactly_the_tolerance_passes() -> None:
    verdict = judge(baseline(), {t: three(recall=0.75) for t in TOPICS}, TOPICS)
    assert verdict.passed


def test_drop_beyond_the_tolerance_fails_and_names_the_metric() -> None:
    samples = {"rnn": three(recall=0.70), "sql-joins": three()}
    verdict = judge(baseline(), samples, TOPICS)
    assert not verdict.passed
    assert verdict.topics[0].status == "regressed"
    assert set(verdict.topics[0].drops) == {"essential_recall"}
    assert verdict.failures() == ["rnn: essential_recall is 0.100 below the baseline"]


def test_the_mean_decides_not_one_bad_sample() -> None:
    # One poor sample among three good ones averages above the tolerance line.
    samples = {"rnn": [sample(recall=0.5), sample(recall=0.95), sample(recall=0.95)]}
    verdict = judge(baseline(), samples | {"sql-joins": three()}, TOPICS)
    assert verdict.passed


def test_each_metric_is_checked_on_its_own() -> None:
    verdict = judge(baseline(), {"rnn": three(order=0.5), "sql-joins": three()}, TOPICS)
    assert not verdict.passed
    assert set(verdict.topics[0].drops) == {"order_correctness"}


def test_a_topic_with_no_baseline_is_pending_and_never_fails() -> None:
    verdict = judge(
        baseline({"rnn": dict(STORED)}),
        {"rnn": three(), "sql-joins": three(recall=0.0, precision=0.0, order=0.0)},
        TOPICS,
    )
    assert verdict.passed
    assert [t.status for t in verdict.topics] == ["ok", "pending"]


def test_a_topic_with_no_samples_is_incomplete_and_fails() -> None:
    verdict = judge(baseline(), {"rnn": three()}, TOPICS)
    assert not verdict.passed
    assert verdict.topics[1].status == "incomplete"
    assert "0 samples" in verdict.failures()[0]


@pytest.mark.parametrize("count", [1, 2, 4])
def test_a_wrong_sample_count_fails(count: int) -> None:
    samples = {"rnn": [sample() for _ in range(count)], "sql-joins": three()}
    verdict = judge(baseline(), samples, TOPICS)
    assert not verdict.passed
    assert verdict.topics[0].status == "incomplete"


def test_a_pass_with_an_empty_baseline_has_every_topic_pending() -> None:
    verdict = judge(baseline({}), {t: three(recall=0.0) for t in TOPICS}, TOPICS)
    assert verdict.passed
    assert {t.status for t in verdict.topics} == {"pending"}


def test_baseline_from_a_full_run_stores_the_means() -> None:
    run = {"rnn": [sample(recall=0.7), sample(recall=0.8), sample(recall=0.9)]}
    run["sql-joins"] = three()
    stored = baseline_from(
        run, TOPICS, prompt_id="map_prerequisites@v1", model="m", recorded_on="2026-12-13"
    )
    assert stored.topics["rnn"]["essential_recall"] == pytest.approx(0.8)
    assert stored.topics["sql-joins"] == {m: 0.8 for m in METRICS}
    assert stored.samples == 3


def test_baseline_from_refuses_a_partial_run() -> None:
    with pytest.raises(ValueError, match="sql-joins: 0 samples"):
        baseline_from(
            {"rnn": three()}, TOPICS, prompt_id="p@v1", model="m", recorded_on="2026-12-13"
        )


def test_recording_then_judging_the_same_run_passes() -> None:
    run = {t: three(recall=0.6, precision=0.7, order=0.9) for t in TOPICS}
    stored = baseline_from(run, TOPICS, prompt_id="p@v1", model="m", recorded_on="2026-12-13")
    assert judge(stored, run, TOPICS).passed
    worse = run | {"rnn": three(recall=0.5, precision=0.7, order=0.9)}
    assert not judge(stored, worse, TOPICS).passed


def test_a_baseline_rejects_a_missing_or_unknown_metric() -> None:
    with pytest.raises(ValidationError):
        Baseline(
            prompt_id="p@v1",
            model="m",
            recorded_on="d",
            topics={"rnn": {"essential_recall": 0.8}},
        )


def test_a_baseline_rejects_a_mean_outside_zero_to_one() -> None:
    with pytest.raises(ValidationError):
        Baseline(
            prompt_id="p@v1",
            model="m",
            recorded_on="d",
            topics={"rnn": {m: 1.5 for m in METRICS}},
        )


def test_a_baseline_rejects_an_unknown_field() -> None:
    with pytest.raises(ValidationError):
        Baseline.model_validate({"prompt_id": "p@v1", "model": "m", "recorded_on": "d", "x": 1})


def test_the_committed_baseline_parses_and_starts_with_no_topics() -> None:
    stored = load_baseline()
    assert stored.topics == {}
    assert stored.tolerance == 0.05
    assert stored.samples == 3


def test_write_and_read_a_baseline_round_trips(tmp_path: Path) -> None:
    stored = baseline_from(
        {t: three() for t in TOPICS}, TOPICS, prompt_id="p@v1", model="m", recorded_on="2026-12-13"
    )
    path = write_baseline(stored, tmp_path)
    assert json.loads(path.read_text("utf-8"))["prompt_id"] == "p@v1"
    assert load_baseline(tmp_path) == stored
    assert LIVE_ROOT.name == "live"


def test_report_and_result_name_the_prompt_model_and_date() -> None:
    samples = {t: three() for t in TOPICS}
    verdict = judge(baseline(), samples, TOPICS)
    report = render(
        verdict,
        samples,
        prompt_id="map_prerequisites@v1",
        model="claude-sonnet-5-5",
        today="2026-12-13",
        baseline=baseline(),
    )
    assert "`map_prerequisites@v1`" in report and "`claude-sonnet-5-5`" in report
    assert "2026-12-13" in report
    payload = json.loads(
        result_json(
            verdict,
            samples,
            prompt_id="map_prerequisites@v1",
            model="claude-sonnet-5-5",
            today="2026-12-13",
        )
    )
    assert (payload["prompt_id"], payload["model"], payload["date"]) == (
        "map_prerequisites@v1",
        "claude-sonnet-5-5",
        "2026-12-13",
    )
    assert payload["passed"] is True


def _prompt_root(tmp_path: Path, versions: tuple[int, ...]) -> PromptStore:
    """A prompt folder with the map prompt at each version, copied from the released v1 text."""
    text = (DEFAULT_ROOT / "map_prerequisites" / "v1.md").read_text("utf-8")
    folder = tmp_path / "map_prerequisites"
    folder.mkdir()
    for version in versions:
        (folder / f"v{version}.md").write_text(text.replace("version: 1", f"version: {version}"))
    return PromptStore(root=tmp_path)


def test_the_newest_map_prompt_is_the_one_measured(tmp_path: Path) -> None:
    assert current_map_prompt(_prompt_root(tmp_path, (1, 2))) == "map_prerequisites@v2"


def test_the_map_prompt_on_disk_resolves_to_a_version() -> None:
    assert current_map_prompt().startswith("map_prerequisites@v")


def test_a_folder_without_the_map_prompt_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no prompt files for map_prerequisites"):
        current_map_prompt(PromptStore(root=tmp_path))
