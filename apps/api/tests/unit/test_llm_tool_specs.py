"""The tool-step vocabulary: what a tool may look like, and what a step's text is."""

import json

import pytest

from synapse.platform.llm.config import RoleSpec, load_llm_config
from synapse.platform.llm.steps import FinalAnswer, ToolCall, ToolSpec, outcome_text

SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}}


@pytest.mark.parametrize("name", ["lookup", "lookup_concept", "a" * 64])
def test_a_tool_name_may_be_lower_case_letters_digits_and_underscores(name: str) -> None:
    assert ToolSpec(name, "Does a thing.", SCHEMA).name == name


@pytest.mark.parametrize("name", ["", "Lookup", "1lookup", "look-up", "a b", "a" * 65, "x.y"])
def test_a_bad_tool_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="tool name"):
        ToolSpec(name, "Does a thing.", SCHEMA)


@pytest.mark.parametrize("description", ["", "   ", "x" * 501])
def test_a_tool_needs_a_short_description(description: str) -> None:
    with pytest.raises(ValueError, match="description"):
        ToolSpec("lookup", description, SCHEMA)


@pytest.mark.parametrize("schema", [{}, {"type": "string"}, {"properties": {}}])
def test_a_tool_input_schema_is_an_object_schema(schema: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="input schema"):
        ToolSpec("lookup", "Does a thing.", schema)


def test_a_tool_call_and_a_final_answer_are_different_outcomes() -> None:
    assert not isinstance(FinalAnswer("rnn"), ToolCall)
    assert not isinstance(ToolCall("lookup", {}), FinalAnswer)


def test_a_tool_call_text_is_its_name_and_arguments_as_json() -> None:
    text = outcome_text(ToolCall("lookup", {"name": "rnn"}))
    assert json.loads(text) == {"tool": "lookup", "arguments": {"name": "rnn"}}


def test_a_final_answer_text_is_the_answer() -> None:
    assert outcome_text(FinalAnswer("Start here.")) == "Start here."


def test_a_role_model_can_make_tool_calls_unless_marked_otherwise() -> None:
    assert RoleSpec(provider="fixture", model="m").tool_use is True
    assert RoleSpec(provider="fixture", model="m", tool_use=False).tool_use is False


def test_the_shipped_role_models_can_make_tool_calls() -> None:
    config = load_llm_config()
    assert config.spec("large").tool_use is True
    assert config.spec("small").tool_use is True
