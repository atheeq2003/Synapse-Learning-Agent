"""The tool-step vocabulary: the closed tool list an agent offers and what the model sends back.

Only the agent layer (`synapse.agents`) and the gateway's `step` use these types; import-linter
keeps every other module out (`.importlinter`, "only agents may use the tool-step vocabulary").
A tool is data: a name, a description and a JSON Schema object for its arguments. The model picks
one of the offered tools or answers in text. Whatever comes back is a proposal: the caller parses
the arguments and checks them before anything runs.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Final

TOOL_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")
DESCRIPTION_LIMIT: Final = 500


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call: what it is called, what it does, what its arguments look like."""

    name: str
    description: str
    input_schema: dict[str, Any]

    def __post_init__(self) -> None:
        if TOOL_NAME.fullmatch(self.name) is None:
            raise ValueError("a tool name is 1 to 64 lower-case letters, digits or underscores")
        if not self.description.strip() or len(self.description) > DESCRIPTION_LIMIT:
            raise ValueError(f"a tool description is 1 to {DESCRIPTION_LIMIT} characters")
        if self.input_schema.get("type") != "object":
            raise ValueError("a tool's input schema is a JSON Schema object")


@dataclass(frozen=True)
class ToolCall:
    """The model asked to run `name` with `arguments`. Not checked yet: the caller checks them."""

    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class FinalAnswer:
    """The model answered in text and asked for no tool."""

    text: str


StepOutcome = ToolCall | FinalAnswer


def outcome_text(outcome: StepOutcome) -> str:
    """The text a step produced, for the usage count and the recorder (only when text is traced)."""
    if isinstance(outcome, FinalAnswer):
        return outcome.text
    return json.dumps({"tool": outcome.name, "arguments": outcome.arguments}, ensure_ascii=False)
