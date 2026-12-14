"""Only the agent layer and the gateway call a tool step (ADR 0013).

Import-linter keeps the tool-step types out of other modules. A method call needs no import, so
this scan checks the call itself: a `.step(` on the gateway anywhere else is a failure.
"""

import ast
from pathlib import Path

SYNAPSE = Path(__file__).resolve().parents[2] / "synapse"
ALLOWED = (SYNAPSE / "agents", SYNAPSE / "platform" / "llm" / "gateway.py")


def gateway_step_calls(source: str) -> int:
    """How many calls in `source` are `<gateway>.step(...)`: the receiver names the gateway."""
    count = 0
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "step"
        ):
            receiver = ast.unparse(node.func.value).lower()
            if "gateway" in receiver or receiver == "gw":
                count += 1
    return count


def test_the_scan_sees_a_gateway_step_call() -> None:
    assert gateway_step_calls("await self.gateway.step('p', tools=[])") == 1
    assert gateway_step_calls("await gw.step('p', tools=[])") == 1


def test_the_scan_ignores_other_steps() -> None:
    assert gateway_step_calls("scoring.step(total, event)") == 0


def test_only_the_agent_layer_and_the_gateway_call_a_gateway_step() -> None:
    offenders = []
    for path in sorted(SYNAPSE.rglob("*.py")):
        if any(path == allowed or allowed in path.parents for allowed in ALLOWED):
            continue
        if gateway_step_calls(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(SYNAPSE)))
    assert offenders == []
