"""The supervisor's routing eval: offline, through the real gateway and the real prompt file. The
fixture model gives each case's reply, including the reply an obedient model would give to an
injection in the request. A case passes when the route is the one it names, the call carries no
tools, and the request is one quoted block. The cases live in `evals/agent_routing/cases.json` at
the repository root. Add a case there when a new way of steering the route turns up.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from synapse.agents import supervisor
from synapse.platform.llm.adapters.base import Completion, LlmRequest, Usage
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.llm import FakeRecorder, gateway

pytestmark = pytest.mark.anyio

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[4] / "evals/agent_routing/cases.json").read_text("utf-8")
)["cases"]
LEARNER = UUID(int=7)


@dataclass
class Replying:
    """A fixture model that gives the reply the case names, whatever the request says."""

    reply: str
    tool_use: bool = False
    sent: list[LlmRequest] = field(default_factory=list)

    async def complete(self, request: LlmRequest) -> Completion:
        self.sent.append(request)
        return Completion(text=self.reply, usage=Usage(input_tokens=40, output_tokens=8))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
async def test_a_routing_case_gives_its_route(case: dict[str, Any]) -> None:
    model = Replying(case["reply"])
    decision = await supervisor.decide(
        gateway(DEFAULT_ROOT, FakeRecorder(), model), user_id=LEARNER, request=case["request"]
    )
    assert decision.route == tuple(case["route"])
    (sent,) = model.sent
    assert sent.tools == ()
    assert sent.messages[-1].content.count('<data name="request">') == 1
    assert sent.messages[-1].content.count("</data>") == 1
