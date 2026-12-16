"""The monthly cost report's pieces: the month bounds, the Langfuse query and its reading, and the
comparison by `user_ref`. The Langfuse client is a fake; no network."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from synapse.budget import cost_report
from synapse.budget.core.reconcile import Reconciliation
from synapse.cli.main import main
from synapse.platform.llm.langfuse import (
    CostReadError,
    LangfuseCosts,
    cost_query,
    musd_from_response,
)

START = datetime(2026, 11, 1, tzinfo=UTC)
END = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("month", "first", "next_month"),
    [
        ("2026-12", datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        ("2026-02", datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)),
    ],
)
def test_a_month_runs_from_its_first_instant_to_the_next_month(
    month: str, first: datetime, next_month: datetime
) -> None:
    assert cost_report.month_bounds(month) == (first, next_month)


@pytest.mark.parametrize(
    "month", ["2026-13", "2026-00", "2026/12", "26-12", "2026-1", "", "+026-12", "٢٠٢٦-12"]
)
def test_anything_but_a_month_is_refused(month: str) -> None:
    with pytest.raises(ValueError):
        cost_report.month_bounds(month)


def test_the_query_filters_one_user_ref_and_environment_and_sums_the_cost() -> None:
    query = json.loads(cost_query("ref-123", "hosted", START, END))
    assert query["view"] == "observations"
    assert query["metrics"] == [{"measure": "totalCost", "aggregation": "sum"}]
    assert query["filters"] == [
        {"column": "userId", "operator": "=", "value": "ref-123", "type": "string"},
        {"column": "environment", "operator": "=", "value": "hosted", "type": "string"},
    ]
    assert query["fromTimestamp"] == START.isoformat()
    assert query["toTimestamp"] == END.isoformat()
    assert "dimensions" not in query


def test_no_row_means_nothing_was_recorded() -> None:
    assert musd_from_response([]) == 0


def test_the_usd_total_becomes_whole_micro_usd() -> None:
    assert musd_from_response([{"totalCost_sum": 0.0123}]) == 12_300
    assert musd_from_response([{"totalCost_sum": 2}]) == 2_000_000


@pytest.mark.parametrize(
    "row",
    [{}, {"totalCost_sum": None}, {"totalCost_sum": "1.0"}, {"totalCost_sum": True}],
)
def test_an_answer_of_another_shape_is_an_error(row: dict[str, Any]) -> None:
    with pytest.raises(CostReadError, match="total"):
        musd_from_response([row])


class FakeMetrics:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.queries: list[str] = []

    def metrics(self, *, query: str) -> SimpleNamespace:
        self.queries.append(query)
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(data=self.answer)


def reader_with(answer: Any) -> tuple[LangfuseCosts, FakeMetrics]:
    metrics = FakeMetrics(answer)
    fake = SimpleNamespace(api=SimpleNamespace(metrics=metrics))
    return LangfuseCosts(fake, "test"), metrics  # type: ignore[arg-type]


def test_the_reader_asks_for_one_user_ref_and_returns_micro_usd() -> None:
    reader, metrics = reader_with([{"totalCost_sum": 0.5}])
    assert asyncio.run(reader.traced_musd("ref-1", START, END)) == 500_000
    assert json.loads(metrics.queries[0])["filters"][0]["value"] == "ref-1"


def test_a_langfuse_failure_is_reported_by_class_name_only() -> None:
    reader, _ = reader_with(RuntimeError("the query text with ref-1 in it"))
    with pytest.raises(CostReadError) as failed:
        asyncio.run(reader.traced_musd("ref-1", START, END))
    assert str(failed.value) == "RuntimeError"
    assert "ref-1" not in str(failed.value)


class DictReader:
    def __init__(self, totals: dict[str, int]) -> None:
        self.totals = totals
        self.asked: list[str] = []

    async def traced_musd(self, user_ref: str, start: datetime, end: datetime) -> int:
        assert (start, end) == (START, END)
        self.asked.append(user_ref)
        return self.totals.get(user_ref, 0)


def test_compare_reconciles_each_settled_user_by_its_user_ref() -> None:
    alice, bob = UUID(int=1), UUID(int=2)
    refs = {alice: "ref-alice", bob: "ref-bob"}
    reader = DictReader({"ref-alice": 1_010_000, "ref-bob": 1_500_000})
    result = asyncio.run(
        cost_report.compare(
            {alice: 1_000_000, bob: 1_000_000},
            reader,
            ref_of=refs.__getitem__,
            first=START,
            next_month=END,
        )
    )
    assert isinstance(result, Reconciliation)
    assert result.mismatched == ("ref-bob",)
    assert sorted(reader.asked) == ["ref-alice", "ref-bob"]


def test_compare_with_nothing_settled_asks_nothing() -> None:
    reader = DictReader({})
    result = asyncio.run(cost_report.compare({}, reader, ref_of=str, first=START, next_month=END))
    assert result.ok and result.users == 0
    assert reader.asked == []


def test_the_command_refuses_a_bad_month_before_reading_any_setting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["cost-report", "--month", "2026-13"]) == 1
    assert "YYYY-MM" in capsys.readouterr().err
