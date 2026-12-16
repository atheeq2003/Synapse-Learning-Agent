"""Write the API reference page from the committed OpenAPI document.

`packages/api-client/openapi.json` is the contract the API serves and the web client is generated
from. This turns it into `docs/api-reference.md`. Standard library only.

    uv run --no-project python tools/docs/openapi_reference.py            # write the page
    uv run --no-project python tools/docs/openapi_reference.py --check    # fail when it is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO: Path = Path(__file__).resolve().parents[2]
SPEC: Path = REPO / "packages" / "api-client" / "openapi.json"
PAGE: Path = REPO / "docs" / "api-reference.md"

METHODS = ("get", "post", "put", "patch", "delete")

HEADER = """# API reference

This page is generated from the OpenAPI document the API serves
([`packages/api-client/openapi.json`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/packages/api-client/openapi.json)).
Do not edit it by hand: run `uv run --no-project python tools/docs/openapi_reference.py` after a
route or schema change. CI fails when it is out of date.

Every route is under `/v1`. Errors are `application/problem+json` (RFC 9457) with a stable `code`.
Routes that change data carry the `X-Synapse-CSRF` header and need the session cookie; the
`effects` column says what a route does: `read`, `write` (changes data) or `llm` (calls a model).
"""


def cell(text: object) -> str:
    """Make a value safe inside a Markdown table cell."""
    return " ".join(str(text or "").replace("|", "\\|").split())


def type_of(schema: dict[str, Any]) -> str:
    """A short name for a schema: a component name, a primitive, a list or a union."""
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "enum" in schema:
        return "enum: " + ", ".join(f"`{value}`" for value in schema["enum"])
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return " or ".join(type_of(option) for option in schema[key])
    if "allOf" in schema:
        return " and ".join(type_of(option) for option in schema["allOf"])
    kind = schema.get("type", "object")
    if kind == "array":
        return f"list of {type_of(schema.get('items', {}))}"
    if kind == "object" and "additionalProperties" in schema:
        return "map"
    return str(kind)


def ref_name(content: dict[str, Any]) -> str | None:
    for media in content.values():
        schema = media.get("schema", {})
        if schema:
            return type_of(schema)
    return None


def render_operation(path: str, method: str, operation: dict[str, Any]) -> list[str]:
    effects = ", ".join(operation.get("x-synapse-effects", [])) or "-"
    lines = [f"### `{method.upper()} {path}`", ""]
    summary = operation.get("summary", "")
    if summary:
        lines += [summary, ""]
    description = operation.get("description", "")
    if description:
        lines += [description, ""]
    lines += [f"Operation `{operation.get('operationId', '')}`. Effects: {effects}.", ""]

    parameters = operation.get("parameters", [])
    if parameters:
        lines += ["| Parameter | In | Required | Type | Meaning |", "|---|---|---|---|---|"]
        for parameter in parameters:
            lines.append(
                "| {} | {} | {} | {} | {} |".format(
                    cell(f"`{parameter['name']}`"),
                    cell(parameter.get("in")),
                    "yes" if parameter.get("required") else "no",
                    cell(type_of(parameter.get("schema", {}))),
                    cell(parameter.get("description")),
                )
            )
        lines.append("")

    body = operation.get("requestBody")
    if body:
        lines += [f"Request body: {ref_name(body.get('content', {})) or 'none'}.", ""]

    responses = operation.get("responses", {})
    if responses:
        lines += ["| Status | Body | Meaning |", "|---|---|---|"]
        for status, response in responses.items():
            lines.append(
                "| {} | {} | {} |".format(
                    cell(status),
                    cell(ref_name(response.get("content", {})) or "none"),
                    cell(response.get("description")),
                )
            )
        lines.append("")
    return lines


def render_schema(name: str, schema: dict[str, Any]) -> list[str]:
    lines = [f"### {name}", ""]
    if schema.get("description"):
        lines += [cell(schema["description"]), ""]
    properties = schema.get("properties")
    if properties:
        required = set(schema.get("required", []))
        lines += ["| Field | Type | Required |", "|---|---|---|"]
        for field, definition in properties.items():
            lines.append(
                "| {} | {} | {} |".format(
                    cell(f"`{field}`"),
                    cell(type_of(definition)),
                    "yes" if field in required else "no",
                )
            )
        lines.append("")
    elif "oneOf" in schema or "anyOf" in schema:
        lines += [f"One of: {type_of(schema)}.", ""]
    elif "enum" in schema:
        lines += [f"One of: {type_of(schema)}.", ""]
    else:
        lines += [f"Type: {type_of(schema)}.", ""]
    return lines


def render(spec: dict[str, Any]) -> str:
    lines = [HEADER]
    lines += ["## Routes", ""]
    for path, item in spec.get("paths", {}).items():
        for method in METHODS:
            if method in item:
                lines += render_operation(path, method, item[method])
    lines += ["## Schemas", ""]
    for name, schema in sorted(spec.get("components", {}).get("schemas", {}).items()):
        lines += render_schema(name, schema)
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail if the page is not what the spec gives")
    parser.add_argument("--spec", type=Path, default=SPEC)
    parser.add_argument("--page", type=Path, default=PAGE)
    args = parser.parse_args(argv)
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    text = render(spec)
    if args.check:
        current = args.page.read_text(encoding="utf-8") if args.page.exists() else ""
        if current != text:
            print(f"{args.page} is out of date: run tools/docs/openapi_reference.py", file=sys.stderr)
            return 1
        print(f"{args.page} is up to date")
        return 0
    args.page.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {args.page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
