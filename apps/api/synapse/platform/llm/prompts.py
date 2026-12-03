"""Versioned prompt files: `prompts/<name>/v<N>.md`, a change is a new file, never an edit.

A file is YAML front matter then the prompt text. Its id is `<name>@v<N>`. Placeholders look like
`{{name}}`; a value goes in as a quoted data block, so text a user typed cannot pass as an
instruction.
"""

import importlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.platform.llm.config import Role
from synapse.platform.llm.errors import LlmPromptError
from synapse.platform.llm.schema_guard import forbidden_fields

DEFAULT_ROOT: Final = Path(__file__).resolve().parents[2] / "prompts"
ID_PATTERN: Final = re.compile(r"(?P<name>[a-z][a-z0-9_]*)@v(?P<version>[1-9][0-9]*)")
FILE_PATTERN: Final = re.compile(r"v(?P<version>[1-9][0-9]*)\.md")
PLACEHOLDER: Final = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
SCHEMA_PATH: Final = re.compile(r"synapse(\.[A-Za-z_][A-Za-z0-9_]*)+")
DEFAULT_MAX_TOKENS: Final = 1024


class PromptMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: int = Field(ge=1)
    role: Role
    # Dotted path of the Pydantic model `structured` parses into; unset for plain text prompts.
    output_schema: str | None = None
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1)
    # How many tokens the answer usually runs to. The budget holds this (capped), not the
    # `max_tokens` ceiling; unset, the ceiling is held.
    expected_output_tokens: int | None = Field(default=None, ge=1)


@dataclass(frozen=True)
class Prompt:
    meta: PromptMeta
    body: str

    @property
    def id(self) -> str:
        return f"{self.meta.name}@v{self.meta.version}"

    def render(self, variables: dict[str, str]) -> str:
        """Fill every placeholder with a quoted data block. Unknown or missing names fail."""
        names = set(PLACEHOLDER.findall(self.body))
        if names != set(variables):
            raise LlmPromptError(f"{self.id}: variables must be exactly {sorted(names)}")
        return PLACEHOLDER.sub(lambda match: _quote(match[1], variables[match[1]]), self.body)

    def output_model(self) -> type[BaseModel]:
        """The schema class named in the front matter, checked to be content-only."""
        path = self.meta.output_schema
        if path is None:
            raise LlmPromptError(f"{self.id}: no output schema")
        if not SCHEMA_PATH.fullmatch(path):
            raise LlmPromptError(f"{self.id}: output schema must be a dotted synapse path")
        module_path, _, class_name = path.rpartition(".")
        try:
            model = getattr(importlib.import_module(module_path), class_name)
        except (ImportError, AttributeError):
            raise LlmPromptError(f"{self.id}: output schema {path} not found") from None
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            raise LlmPromptError(f"{self.id}: output schema {path} is not a Pydantic model")
        bad = forbidden_fields(model)
        if bad:
            raise LlmPromptError(f"{self.id}: schema has forbidden fields {', '.join(bad)}")
        return model


def _quote(name: str, value: str) -> str:
    # `<` is escaped so a value cannot close the block and write instructions after it.
    safe = value.replace("&", "&amp;").replace("<", "&lt;")
    return f'<data name="{name}">\n{safe}\n</data>'


def parse_prompt_id(prompt_id: str) -> tuple[str, int]:
    match = ID_PATTERN.fullmatch(prompt_id)
    if match is None:
        raise LlmPromptError("prompt id must look like name@v1")
    return match["name"], int(match["version"])


def parse_prompt_file(path: Path, root: Path) -> Prompt:
    """Read one file and check its front matter against its place on disk."""
    relative = path.relative_to(root)
    file_match = FILE_PATTERN.fullmatch(path.name)
    if file_match is None or len(relative.parts) != 2:
        raise LlmPromptError(f"{relative.as_posix()}: expected <name>/v<N>.md")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise LlmPromptError(f"{relative.as_posix()}: cannot read it") from None
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0].strip():
        raise LlmPromptError(f"{relative.as_posix()}: missing front matter")
    try:
        meta = PromptMeta.model_validate(yaml.safe_load(parts[1]))
    except (yaml.YAMLError, ValidationError):
        raise LlmPromptError(f"{relative.as_posix()}: invalid front matter") from None
    if meta.name != relative.parts[0] or meta.version != int(file_match["version"]):
        raise LlmPromptError(f"{relative.as_posix()}: front matter name or version does not match")
    return Prompt(meta=meta, body=parts[2].strip())


class PromptStore:
    """Loads prompts from a folder on first use and keeps them."""

    def __init__(self, root: Path = DEFAULT_ROOT) -> None:
        self._root = root
        self._cache: dict[str, Prompt] = {}

    def get(self, prompt_id: str) -> Prompt:
        if prompt_id not in self._cache:
            name, version = parse_prompt_id(prompt_id)
            path = self._root / name / f"v{version}.md"
            if not path.is_file():
                raise LlmPromptError(f"{prompt_id}: no such prompt")
            self._cache[prompt_id] = parse_prompt_file(path, self._root)
        return self._cache[prompt_id]

    def all(self) -> list[Prompt]:
        """Every prompt file under the root, for tests and the immutability check."""
        files = sorted(self._root.glob("*/v*.md"))
        return [parse_prompt_file(path, self._root) for path in files]
