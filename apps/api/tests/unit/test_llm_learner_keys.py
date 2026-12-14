"""The gateway with a learner's own key: the key replaces the instance key for that one call,
writes no budget rows, is not stopped by the breaker, never falls back, and never reaches logs."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from synapse.errors import DomainError
from synapse.platform.llm.adapters.base import (
    Chunk,
    Completion,
    LlmRequest,
    StepCompletion,
    Usage,
)
from synapse.platform.llm.config import LlmConfig, Price, RoleSpec
from synapse.platform.llm.errors import LlmKeyError, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway
from synapse.platform.llm.keys import LearnerKey
from synapse.platform.llm.langfuse import NoopRecorder
from synapse.platform.llm.prompts import PromptStore
from tests.llm import FakeBudget, write_prompt
from tests.telemetry import LogCapture

pytestmark = pytest.mark.anyio

# An obvious fake, never a credential. The log scan looks for it.
FAKE_KEY = "sk-ant-fake-learner-key-canary-0000000000"  # gitleaks:allow (fake test key)
REPLY = "a plain answer"


class BreakerOpenError(DomainError):
    code = "breaker_open"


@dataclass
class ProviderStub:
    """An adapter standing in for the provider. Records each call; fails with `error` if set."""

    error: Exception | None = None
    calls: int = 0

    async def complete(self, request: LlmRequest) -> Completion:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return Completion(REPLY, Usage(3, 2))

    tool_use = False

    async def complete_step(self, request: LlmRequest) -> StepCompletion:  # pragma: no cover
        raise NotImplementedError

    async def stream(self, request: LlmRequest) -> AsyncGenerator[Chunk]:  # pragma: no cover
        yield Chunk(text=REPLY)


@dataclass
class KeysStub:
    """The key port: one saved key for one provider, or none."""

    key: LearnerKey | None = None
    lookups: list[tuple[object, str]] = field(default_factory=list)

    async def resolve(self, user_id: object, provider: str) -> LearnerKey | None:
        self.lookups.append((user_id, provider))
        return self.key


def _config() -> LlmConfig:
    return LlmConfig(
        roles={
            "large": RoleSpec(provider="anthropic", model="claude-test"),
            "small": RoleSpec(provider="anthropic", model="claude-test"),
        },
        prices={"claude-test": Price(input_per_mtok=1_000_000, output_per_mtok=1_000_000)},
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_prompt(tmp_path, "plain", 1, "Say hi.", role="large")
    return tmp_path


def _gateway(
    root: Path,
    *,
    instance: ProviderStub,
    learner: ProviderStub,
    keys: KeysStub,
    budget: FakeBudget | None = None,
    learner_seen: list[str] | None = None,
) -> LlmGateway:
    def learner_adapter(api_key: SecretStr) -> ProviderStub:
        if learner_seen is not None:
            learner_seen.append(api_key.get_secret_value())
        return learner

    return LlmGateway(
        config=_config(),
        prompts=PromptStore(root),
        adapters={"anthropic": instance},
        recorder=NoopRecorder(),
        trace_text=False,
        budget=budget,
        keys=keys,
        learner_adapter=learner_adapter,
    )


def _learner(key: str = FAKE_KEY) -> LearnerKey:
    return LearnerKey("anthropic", SecretStr(key))


async def test_a_learner_key_makes_the_call_with_no_budget_rows(root: Path) -> None:
    instance, learner, budget = ProviderStub(), ProviderStub(), FakeBudget()
    seen: list[str] = []
    keys = KeysStub(_learner())
    gateway = _gateway(
        root, instance=instance, learner=learner, keys=keys, budget=budget, learner_seen=seen
    )
    user = uuid4()

    result = await gateway.generate("plain@v1", user_id=user)

    assert result.text == REPLY
    assert result.learner_key is True
    assert seen == [FAKE_KEY]
    assert learner.calls == 1 and instance.calls == 0
    assert budget.events == []  # no reserve, settle or release: no ledger rows
    assert keys.lookups == [(user, "anthropic")]


async def test_the_breaker_does_not_stop_a_learner_call(root: Path) -> None:
    budget = FakeBudget(refuse=BreakerOpenError())  # the instance breaker is open
    learner = ProviderStub()
    gateway = _gateway(
        root, instance=ProviderStub(), learner=learner, keys=KeysStub(_learner()), budget=budget
    )

    result = await gateway.generate("plain@v1", user_id=uuid4())

    assert result.text == REPLY
    assert learner.calls == 1


async def test_without_a_key_the_call_works_as_before(root: Path) -> None:
    instance, budget = ProviderStub(), FakeBudget()
    learner = ProviderStub()
    gateway = _gateway(root, instance=instance, learner=learner, keys=KeysStub(None), budget=budget)

    result = await gateway.generate("plain@v1", user_id=uuid4())

    assert result.learner_key is False
    assert instance.calls == 1 and learner.calls == 0
    assert budget.events == [("reserve", None), ("settle", result.cost_micro_usd)]


async def test_an_invalid_learner_key_is_named_and_never_falls_back(root: Path) -> None:
    instance = ProviderStub()
    learner = ProviderStub(error=LlmProviderError("auth"))
    gateway = _gateway(root, instance=instance, learner=learner, keys=KeysStub(_learner()))

    with pytest.raises(LlmKeyError) as caught:
        await gateway.generate("plain@v1", user_id=uuid4())

    assert caught.value.reason == "invalid"
    assert caught.value.provider == "anthropic"
    assert instance.calls == 0  # no fallback to the instance key


async def test_a_learner_key_out_of_credit_is_named_and_never_falls_back(root: Path) -> None:
    instance = ProviderStub()
    learner = ProviderStub(error=LlmProviderError("out_of_credit"))
    gateway = _gateway(root, instance=instance, learner=learner, keys=KeysStub(_learner()))

    with pytest.raises(LlmKeyError) as caught:
        await gateway.generate("plain@v1", user_id=uuid4())

    assert caught.value.reason == "out_of_credit"
    assert instance.calls == 0


async def test_shared_content_never_uses_a_learner_key(root: Path) -> None:
    """Shared content (the concept graph, question bank) has no user, so no learner key applies."""
    instance, learner, keys = ProviderStub(), ProviderStub(), KeysStub(_learner())
    gateway = _gateway(root, instance=instance, learner=learner, keys=keys)

    result = await gateway.generate("plain@v1", shared=True)

    assert result.learner_key is False
    assert keys.lookups == []
    assert instance.calls == 1 and learner.calls == 0


async def test_the_key_never_appears_in_logs(root: Path, logs: LogCapture) -> None:
    keys = KeysStub(_learner())
    ok = _gateway(root, instance=ProviderStub(), learner=ProviderStub(), keys=keys)
    failing = _gateway(
        root,
        instance=ProviderStub(),
        learner=ProviderStub(error=LlmProviderError("auth")),
        keys=keys,
    )
    await ok.generate("plain@v1", user_id=uuid4())
    with pytest.raises(LlmKeyError):
        await failing.generate("plain@v1", user_id=uuid4())

    assert logs.events("llm_call"), "the calls should be logged"
    assert FAKE_KEY not in logs.text
    assert FAKE_KEY not in repr(_learner())


def test_the_learner_key_repr_hides_the_value() -> None:
    assert FAKE_KEY not in repr(_learner())
    assert "redacted" in repr(_learner())
