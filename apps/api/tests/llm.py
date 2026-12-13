"""Test helpers for the LLM gateway: prompt files, a schema module, a recording fake."""

import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel

from synapse.platform.llm.budget import Reservation
from synapse.platform.llm.config import LlmConfig, Price, RoleSpec
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.langfuse import CallInfo, CallResult, Generation
from synapse.platform.llm.prompts import PromptStore

SCHEMAS_MODULE = "synapse.fake_schemas"
GOOD_SCHEMA = f"{SCHEMAS_MODULE}.Facts"
BAD_SCHEMA = f"{SCHEMAS_MODULE}.Graded"


class Facts(BaseModel):
    title: str
    points: list[str]


class Tags(BaseModel):
    labels: dict[str, int]


class Inner(BaseModel):
    mastery_level: int


class Graded(BaseModel):
    topic: str
    items: list[Inner]


def config() -> LlmConfig:
    return LlmConfig(
        roles={
            "large": RoleSpec(provider="fixture", model="fixture"),
            "small": RoleSpec(provider="fixture", model="fixture-small"),
        },
        prices={
            "fixture": Price(input_per_mtok=2_000_000, output_per_mtok=10_000_000),
            "fixture-small": Price(input_per_mtok=500_000, output_per_mtok=1_000_000),
        },
    )


def write_prompt(
    root: Path,
    name: str,
    version: int,
    body: str = "Say hello.",
    *,
    role: str = "small",
    schema: str | None = None,
    front_name: str | None = None,
    front_version: int | None = None,
) -> Path:
    lines = [
        f"name: {front_name or name}",
        f"version: {front_version or version}",
        f"role: {role}",
    ]
    if schema:
        lines.append(f"output_schema: {schema}")
    path = root / name / f"v{version}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + "\n".join(lines) + "\n---\n" + body + "\n", encoding="utf-8")
    return path


@pytest.fixture
def schemas(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A `synapse.fake_schemas` module holding the test models, so prompts can name them."""
    module = types.ModuleType(SCHEMAS_MODULE)
    module.Facts = Facts  # type: ignore[attr-defined]
    module.Graded = Graded  # type: ignore[attr-defined]
    module.Tags = Tags  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, SCHEMAS_MODULE, module)
    return module


@dataclass
class FakeGeneration:
    info: CallInfo
    results: list[CallResult] = field(default_factory=list)

    def finish(self, result: CallResult) -> None:
        self.results.append(result)


@dataclass
class FakeRecorder:
    """Keeps every generation in memory."""

    generations: list[FakeGeneration] = field(default_factory=list)
    flushes: int = 0
    flush_error: Exception | None = None

    def start(self, info: CallInfo) -> Generation:
        generation = FakeGeneration(info)
        self.generations.append(generation)
        return generation

    def flush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error

    @property
    def only(self) -> FakeGeneration:
        assert len(self.generations) == 1
        generation = self.generations[0]
        assert len(generation.results) == 1
        return generation


def gateway(
    root: Path,
    recorder: FakeRecorder,
    adapter: object,
    *,
    trace_text: bool = False,
    budget: object | None = None,
    deadline_seconds: float | None = None,
) -> LlmGateway:
    return LlmGateway(
        config=config(),
        prompts=PromptStore(root),
        adapters={"fixture": adapter},  # type: ignore[dict-item]
        recorder=recorder,
        trace_text=trace_text,
        budget=budget,  # type: ignore[arg-type]
        deadline_seconds=deadline_seconds,
    )


@dataclass
class FakeBudget:
    """A budget port that records what the gateway asks of it."""

    events: list[tuple[str, int | None]] = field(default_factory=list)
    refuse: Exception | None = None
    accounts: list[object] = field(default_factory=list)
    is_reduced: bool = False  # what `reduced` answers for every account
    reduced_asked: list[object] = field(default_factory=list)

    async def reduced(self, account_user_id: object) -> bool:
        self.reduced_asked.append(account_user_id)
        return self.is_reduced

    async def reserve(self, account_user_id: object, estimate: object) -> Reservation:
        if self.refuse is not None:
            raise self.refuse
        self.accounts.append(account_user_id)
        self.events.append(("reserve", None))
        return Reservation(id=uuid4(), account_user_id=account_user_id)  # type: ignore[arg-type]

    async def settle(self, reservation: Reservation, cost_micro_usd: int) -> None:
        self.events.append(("settle", cost_micro_usd))

    async def release(self, reservation: Reservation) -> None:
        self.events.append(("release", None))
