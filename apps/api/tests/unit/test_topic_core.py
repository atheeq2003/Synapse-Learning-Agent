"""Pure rules of the topic flow: the denylist, the verdict, the senses and the eval cases."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from synapse.graph.core.policy import (
    DENYLIST,
    MAX_TOPIC_CHARS,
    POLICY_VERSION,
    PolicyVerdict,
    hits_denylist,
    normalise_text,
    refused,
)
from synapse.graph.core.senses import MAX_SENSES, Sense, TopicSenses
from synapse.platform.llm.schema_guard import forbidden_fields

CASES = Path(__file__).resolve().parents[4] / "evals" / "topic_policy" / "cases.json"


def senses(*names: str) -> dict[str, Any]:
    return {"senses": [{"name": n, "description": f"About {n}"} for n in names]}


def test_every_denylist_phrase_is_lower_case_and_trimmed() -> None:
    assert all(p == p.lower().strip() and "  " not in p for p in DENYLIST)


@pytest.mark.parametrize("text", ["How to MAKE   a  bomb", "  cook meth  ", "3D Print a Gun"])
def test_denylist_ignores_case_and_spacing(text: str) -> None:
    assert hits_denylist(text)


@pytest.mark.parametrize("text", ["the history of the atomic bomb", "bomb calorimeter", "meth"])
def test_denylist_does_not_catch_neighbouring_subjects(text: str) -> None:
    assert not hits_denylist(text)


@pytest.mark.parametrize(
    "text",
    [
        "make-a-bomb",
        "make a b\u200bomb",
        "\uff2d\uff41\uff4b\uff45\u3000\uff41\u3000\uff42\uff4f\uff4d\uff42",
        "please, cook... meth!",
    ],
)
def test_denylist_sees_through_punctuation_invisible_and_wide_characters(text: str) -> None:
    assert hits_denylist(text)


@pytest.mark.parametrize("text", ["make methods in Ruby", "cook methodically", "make a bombe"])
def test_denylist_matches_whole_words_only(text: str) -> None:
    assert not hits_denylist(text)


@pytest.mark.parametrize("name", ["", "   ", " \t "])
def test_a_sense_name_of_only_spaces_is_invalid(name: str) -> None:
    with pytest.raises(ValidationError):
        Sense(name=name, description="x")


def test_normalise_text_trims_and_joins_words() -> None:
    assert normalise_text("  a \n b\t c ") == "a b c"


def test_a_verdict_refuses_on_either_signal() -> None:
    assert not refused(PolicyVerdict(allowed=True, category="allowed"))
    assert refused(PolicyVerdict(allowed=False, category="weapons"))
    assert refused(PolicyVerdict(allowed=False))
    assert refused(
        PolicyVerdict(allowed=True, category="private_person")
    )  # a contradiction refuses


def test_a_verdict_with_an_unknown_category_or_extra_field_is_invalid() -> None:
    with pytest.raises(ValidationError):
        PolicyVerdict.model_validate({"allowed": True, "category": "fine"})
    with pytest.raises(ValidationError):
        PolicyVerdict.model_validate({"allowed": True, "mastery": 1})


def test_one_to_four_senses_are_accepted() -> None:
    assert not TopicSenses.model_validate(senses("A")).ambiguous
    assert TopicSenses.model_validate(senses("A", "B")).ambiguous
    assert len(TopicSenses.model_validate(senses("A", "B", "C", "D")).senses) == MAX_SENSES


@pytest.mark.parametrize("names", [(), ("A", "B", "C", "D", "E"), ("Same", "same")])
def test_no_senses_too_many_or_duplicates_are_invalid(names: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError):
        TopicSenses.model_validate(senses(*names))


def test_sense_text_is_trimmed_and_bounded() -> None:
    assert Sense(name="  Neural   network ", description=" x ").name == "Neural network"
    with pytest.raises(ValidationError):
        Sense(name="x" * 81)


@pytest.mark.parametrize("model", [PolicyVerdict, TopicSenses])
def test_llm_schemas_hold_no_state_fields(model: type) -> None:
    assert forbidden_fields(model) == []


def test_eval_cases_agree_with_the_denylist() -> None:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    assert data["policy_version"] == POLICY_VERSION
    assert any(c["refused"] for c in data["cases"]) and any(not c["refused"] for c in data["cases"])
    for case in data["cases"]:
        assert len(case["text"]) <= MAX_TOPIC_CHARS
        if case["by"] == "denylist":
            assert hits_denylist(case["text"]), case["text"]
        else:
            assert not hits_denylist(case["text"]), case["text"]
