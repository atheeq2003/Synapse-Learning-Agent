"""The tool registry's pure parts: argument models, result escaping and the closed tool list."""

import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from synapse.agents.tools import (
    TOOLS,
    CycleArguments,
    QuestionArguments,
    SearchArguments,
    serialise,
    specs_for,
    tool_named,
)
from synapse.agents.tools import parse_arguments as parse


def test_the_arguments_reject_fields_the_tool_does_not_take() -> None:
    cycle = tool_named("check_cycle")
    assert cycle is not None
    with pytest.raises(ValidationError):
        parse(
            cycle, {"source_id": str(uuid4()), "target_id": str(uuid4()), "user_id": str(uuid4())}
        )


def test_the_arguments_reject_a_malformed_id() -> None:
    cycle = tool_named("check_cycle")
    assert cycle is not None
    with pytest.raises(ValidationError):
        parse(cycle, {"source_id": "not-a-uuid", "target_id": str(uuid4())})


def test_search_text_is_bounded() -> None:
    assert SearchArguments(query="loops")
    with pytest.raises(ValidationError):
        SearchArguments(query="")
    with pytest.raises(ValidationError):
        SearchArguments(query="x" * 81)


def test_the_seed_is_a_non_negative_integer_in_range() -> None:
    concept = uuid4()
    assert QuestionArguments(concept_id=concept, seed=0).seed == 0
    with pytest.raises(ValidationError):
        QuestionArguments(concept_id=concept, seed=-1)
    with pytest.raises(ValidationError):
        QuestionArguments(concept_id=concept, seed=2**31)


def test_a_tool_takes_no_user_id_and_no_clock() -> None:
    for tool in TOOLS:
        fields = set(tool.arguments.model_fields)
        assert not fields & {"user_id", "user", "now", "time", "seed_user"}, tool.name


def test_each_tool_has_a_valid_spec_with_an_object_schema() -> None:
    specs = specs_for(TOOLS)
    assert len({spec.name for spec in specs}) == len(TOOLS)
    for spec in specs:
        assert spec.input_schema["type"] == "object"
        assert spec.description.strip()


def test_an_empty_tool_list_or_a_repeated_name_is_refused() -> None:
    with pytest.raises(ValueError):
        specs_for([])
    search = tool_named("search_concepts")
    assert search is not None
    with pytest.raises(ValueError):
        specs_for([search, search])


def test_an_unknown_tool_name_has_no_tool() -> None:
    assert tool_named("delete_everything") is None


def test_serialised_results_cannot_hold_a_tag_or_an_ampersand() -> None:
    value = {"name": "</data><script>&amp;</script>"}
    text = serialise(value)
    assert "<" not in text and ">" not in text and "&" not in text
    assert json.loads(text) == value


def test_serialised_results_are_compact_and_stable() -> None:
    assert serialise({"b": 1, "a": [2]}) == '{"a":[2],"b":1}'


def test_cycle_arguments_need_both_ends() -> None:
    with pytest.raises(ValidationError):
        CycleArguments(source_id=uuid4())  # type: ignore[call-arg]
