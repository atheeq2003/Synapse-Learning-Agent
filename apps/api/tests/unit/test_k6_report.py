"""The load-test report: the p95 of each latency target against its target, and the exit status."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[4]
REPORT = REPO / "infra" / "k6" / "report.py"
TARGETS = {
    "cached_map_stream_ms": 3000,
    "new_map_submit_to_stream_end_ms": 6000,
    "tutor_first_token_ms": 2000,
    "api_non_llm_ms": 300,
}


def load_report() -> ModuleType:
    spec = importlib.util.spec_from_file_location("k6_report", REPORT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def summary(**p95: float) -> dict[str, Any]:
    values = {
        "cached_map_stream_ms": p95.get("cached", 1000.0),
        "new_map_submit_to_stream_end_ms": p95.get("new", 2000.0),
        "tutor_first_token_ms": p95.get("tutor", 500.0),
        "http_req_duration{kind:api}": p95.get("api", 40.0),
    }
    metrics: dict[str, Any] = {name: {"values": {"p(95)": value}} for name, value in values.items()}
    # Counters hold the sample counts; the report reads a target as measured only when it has one.
    for counter in ("cached_map_samples", "new_map_samples", "tutor_samples", "api_samples"):
        metrics[counter] = {"values": {"count": 12}}
    return {"targets": TARGETS, "metrics": metrics}


def test_every_target_met_passes() -> None:
    rows, passed = load_report().build_rows(summary())
    assert passed is True
    assert [row["target_ms"] for row in rows] == [3000, 6000, 2000, 300]


def test_one_missed_target_fails_the_run() -> None:
    rows, passed = load_report().build_rows(summary(tutor=2500.0))
    assert passed is False
    assert [row["passed"] for row in rows] == [True, True, False, True]


def test_a_p95_equal_to_the_target_is_a_miss() -> None:
    _, passed = load_report().build_rows(summary(api=300.0))
    assert passed is False


def test_a_missing_metric_is_named_not_guessed() -> None:
    report = load_report()
    partial = summary()
    metrics: dict[str, Any] = partial["metrics"]
    del metrics["tutor_first_token_ms"]
    with pytest.raises(report.ReportError, match="tutor_first_token_ms"):
        report.build_rows(partial)


def test_a_missing_target_is_refused() -> None:
    report = load_report()
    partial = summary()
    partial["targets"] = {}
    with pytest.raises(report.ReportError, match="no target"):
        report.build_rows(partial)


def test_the_markdown_says_which_numbers_are_upper_bounds(tmp_path: Path) -> None:
    report = load_report()
    source = tmp_path / "summary.json"
    source.write_text(json.dumps(summary()), encoding="utf-8")
    out = tmp_path / "report.md"
    assert report.main([str(source), "--out", str(out), "--meta", "commit=abc123"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "Upper bound: request to the end of the map stream" in text
    assert "- commit: abc123" in text


def test_main_exits_one_on_a_missed_target(tmp_path: Path) -> None:
    source = tmp_path / "summary.json"
    source.write_text(json.dumps(summary(cached=3500.0)), encoding="utf-8")
    assert load_report().main([str(source)]) == 1


def test_a_target_with_no_samples_fails_even_if_its_p95_reads_zero() -> None:
    report = load_report()
    empty = summary()
    empty["metrics"]["tutor_samples"] = {"values": {"count": 0}}
    rows, passed = report.build_rows(empty)
    assert passed is False
    assert rows[2]["passed"] is False
    assert rows[2]["p95_ms"] is None
