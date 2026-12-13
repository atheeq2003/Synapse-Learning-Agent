"""The "More depth" request carries only a concept id and a depth: no free text."""

from typing import Any

import pytest
from pydantic import ValidationError

from synapse.graph.core.extend import MAX_EXTEND_DEPTH
from synapse.http.v1.extensions import ExtensionRequest

CONCEPT = "00000000-0000-4000-8000-0000000000aa"


def test_the_request_schema_has_only_a_concept_id_and_a_depth() -> None:
    schema = ExtensionRequest.model_json_schema()
    assert set(schema["properties"]) == {"concept_id", "depth"}
    assert schema.get("additionalProperties") is False
    types = {name: prop.get("type") for name, prop in schema["properties"].items()}
    assert types["depth"] == "integer"
    # The concept id is a UUID string; no other property may be a string (no free text).
    assert schema["properties"]["concept_id"].get("format") == "uuid"
    assert not [name for name, kind in types.items() if kind == "string" and name != "concept_id"]


def test_extra_fields_are_refused_so_free_text_cannot_ride_along() -> None:
    with pytest.raises(ValidationError):
        ExtensionRequest.model_validate({"concept_id": CONCEPT, "depth": 1, "note": "more"})


@pytest.mark.parametrize("depth", [0, MAX_EXTEND_DEPTH + 1, -1])
def test_depth_is_bounded(depth: int) -> None:
    with pytest.raises(ValidationError):
        ExtensionRequest.model_validate({"concept_id": CONCEPT, "depth": depth})


def test_a_valid_request_parses() -> None:
    body: dict[str, Any] = {"concept_id": CONCEPT, "depth": 2}
    parsed = ExtensionRequest.model_validate(body)
    assert parsed.depth == 2 and str(parsed.concept_id) == CONCEPT
