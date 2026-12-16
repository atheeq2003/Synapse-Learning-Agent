"""Tests for the API reference generator. Run: `uv run --no-project --with pytest pytest tools/docs`."""

from __future__ import annotations

import json
from pathlib import Path

import openapi_reference as ref
import pytest

SPEC = {
    "paths": {
        "/v1/things/{thing_id}": {
            "post": {
                "operationId": "post_thing",
                "summary": "Change a thing",
                "x-synapse-effects": ["write"],
                "parameters": [
                    {"name": "thing_id", "in": "path", "required": True, "schema": {"type": "string"}},
                    {
                        "name": "X-Synapse-CSRF",
                        "in": "header",
                        "required": True,
                        "description": "The value | of the cookie.",
                        "schema": {"type": "string"},
                    },
                ],
                "requestBody": {
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ThingIn"}}},
                    "required": True,
                },
                "responses": {
                    "200": {
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Thing"}}},
                        "description": "Successful Response",
                    },
                    "default": {
                        "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
                        "description": "Problem",
                    },
                },
            }
        }
    },
    "components": {
        "schemas": {
            "Thing": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "status": {"enum": ["open", "closed"]},
                },
                "required": ["id"],
            },
            "ThingIn": {"type": "object", "properties": {"name": {"anyOf": [{"type": "string"}, {"type": "null"}]}}},
            "Problem": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
        }
    },
}


def test_render_lists_routes_parameters_and_responses() -> None:
    text = ref.render(SPEC)
    assert "### `POST /v1/things/{thing_id}`" in text
    assert "Operation `post_thing`. Effects: write." in text
    assert "| `thing_id` | path | yes | string |  |" in text
    assert "The value \\| of the cookie." in text
    assert "Request body: ThingIn." in text
    assert "| 200 | Thing | Successful Response |" in text
    assert "| default | Problem | Problem |" in text


def test_render_describes_schemas_with_types_and_required_fields() -> None:
    text = ref.render(SPEC)
    assert "| `id` | string | yes |" in text
    assert "| `tags` | list of string | no |" in text
    assert "| `status` | enum: `open`, `closed` | no |" in text
    assert "| `name` | string or null | no |" in text


def test_render_is_stable_across_calls() -> None:
    assert ref.render(SPEC) == ref.render(SPEC)


def test_check_mode_fails_on_a_stale_page(tmp_path: Path) -> None:
    spec = tmp_path / "openapi.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    page = tmp_path / "api-reference.md"
    page.write_text("old\n", encoding="utf-8")
    assert ref.main(["--check", "--spec", str(spec), "--page", str(page)]) == 1
    assert ref.main(["--spec", str(spec), "--page", str(page)]) == 0
    assert ref.main(["--check", "--spec", str(spec), "--page", str(page)]) == 0


@pytest.mark.skipif(not ref.PAGE.exists(), reason="the committed page is not in this checkout")
def test_committed_api_reference_matches_the_committed_spec() -> None:
    assert ref.main(["--check"]) == 0, "docs/api-reference.md is stale: run the generator"
