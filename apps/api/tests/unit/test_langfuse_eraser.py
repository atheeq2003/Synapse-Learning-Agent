"""The Langfuse trace eraser against a stub of the SDK's API, and the no-keys case."""

import asyncio
from types import SimpleNamespace

import pytest

from synapse.platform.llm.langfuse import (
    ERASE_BATCH,
    LangfuseEraser,
    NoopEraser,
    TraceEraseError,
    TraceEraser,
    build_eraser,
)
from synapse.platform.settings import Settings


class StubApi:
    """Observations of two users; `delete_multiple` removes whole traces after `lag` calls."""

    def __init__(self, traces: dict[str, list[str]], *, page: int = 2, lag: int = 0) -> None:
        self.traces = traces  # user_ref -> trace ids (one observation each, plus a duplicate)
        self.page = page
        self.lag = lag
        self.deleted: list[list[str]] = []
        self.observations = SimpleNamespace(get_many=self.get_many)
        self.trace = SimpleNamespace(delete_multiple=self.delete_multiple)

    def get_many(
        self, *, user_id: str, fields: str, limit: int, cursor: str | None
    ) -> SimpleNamespace:
        assert fields == "core"
        items = [t for t in self.traces.get(user_id, []) for _ in (0, 1)]  # two per trace
        start = int(cursor or 0)
        chunk = items[start : start + self.page]
        more = start + self.page < len(items)
        return SimpleNamespace(
            data=[SimpleNamespace(trace_id=t) for t in chunk],
            meta=SimpleNamespace(cursor=str(start + self.page) if more else None),
        )

    def delete_multiple(self, *, trace_ids: list[str]) -> None:
        self.deleted.append(list(trace_ids))
        if self.lag > 0:
            self.lag -= 1
            return
        for ids in self.traces.values():
            ids[:] = [t for t in ids if t not in trace_ids]


def eraser(api: StubApi) -> LangfuseEraser:
    built = LangfuseEraser.__new__(LangfuseEraser)
    built._api = api
    return built


def test_it_pages_through_the_users_traces_deletes_each_once_and_confirms() -> None:
    api = StubApi({"ref-a": ["t1", "t2", "t3"], "ref-b": ["keep"]})
    remaining = asyncio.run(eraser(api).erase("ref-a"))
    assert remaining == 0
    assert api.deleted == [["t1", "t2", "t3"]]
    assert api.traces == {"ref-a": [], "ref-b": ["keep"]}  # another user's trace untouched


def test_traces_still_listed_after_the_delete_are_reported() -> None:
    api = StubApi({"ref-a": ["t1", "t2"]}, lag=1)
    assert asyncio.run(eraser(api).erase("ref-a")) == 2
    assert asyncio.run(eraser(api).erase("ref-a")) == 0  # a retry finds them gone


def test_deletes_go_in_batches() -> None:
    ids = [f"t{n}" for n in range(ERASE_BATCH + 5)]
    api = StubApi({"ref-a": ids}, page=1000)
    assert asyncio.run(eraser(api).erase("ref-a")) == 0
    assert [len(batch) for batch in api.deleted] == [ERASE_BATCH, 5]


def test_a_user_with_no_traces_makes_no_delete_call() -> None:
    api = StubApi({})
    assert asyncio.run(eraser(api).erase("ref-a")) == 0
    assert api.deleted == []


def test_without_langfuse_keys_there_is_nothing_to_erase(settings: Settings) -> None:
    built: TraceEraser = build_eraser(settings)
    assert isinstance(built, NoopEraser)
    assert asyncio.run(built.erase("ref")) == 0


def test_an_sdk_failure_becomes_a_retryable_error_that_keeps_only_the_class_name() -> None:
    class BoomError(Exception): ...

    api = StubApi({"ref-secret": ["t1"]})

    def fail(**_: object) -> None:
        raise BoomError("GET /observations?userId=ref-secret failed")

    api.observations.get_many = fail
    with pytest.raises(TraceEraseError) as caught:
        asyncio.run(eraser(api).erase("ref-secret"))
    assert str(caught.value) == "BoomError"
    assert "ref-secret" not in str(caught.value)
    assert caught.value.__cause__ is None
