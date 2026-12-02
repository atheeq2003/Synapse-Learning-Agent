"""Output schemas hold content only: no field may carry state, mastery, a due date or "learned".

The model writes content and rubric results; code decides everything about the learner. The check
walks nested models, so a forbidden field cannot hide in a sub-model, list or union. It reads the
names the model emits (aliases too), splits camelCase, and refuses `extra="allow"`, which would
let any key through unseen.
"""

import re
from typing import Final, get_args, get_origin

from pydantic import AliasChoices, AliasPath, BaseModel
from pydantic.fields import FieldInfo

# A field is refused when any word in its name (split on `_` and camelCase) is one of these.
FORBIDDEN_WORDS: Final = frozenset(
    {
        "state",
        "mastery",
        "mastered",
        "learned",
        "due",
        # Memory-model terms: only code computes them.
        "stability",
        "retrievability",
    }
)

_CAMEL: Final = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SEPARATORS: Final = re.compile(r"[_\-\s.]+")


def forbidden_fields(model: type[BaseModel]) -> list[str]:
    """Dotted paths of every field in `model` (and nested models) with a forbidden word."""
    found: list[str] = []
    _walk(model, "", set(), found)
    return found


def _walk(
    model: type[BaseModel], prefix: str, seen: set[type[BaseModel]], found: list[str]
) -> None:
    if model in seen:
        return
    seen.add(model)
    if model.model_config.get("extra") == "allow":
        found.append(f"{prefix}<extra keys allowed>")
    for name, field in model.model_fields.items():
        path = f"{prefix}{name}"
        if any(_is_forbidden(emitted) for emitted in (name, *_alias_names(field))):
            found.append(path)
        for nested in _models_in(field.annotation):
            _walk(nested, f"{path}.", seen, found)


def _is_forbidden(name: str) -> bool:
    for word in _SEPARATORS.split(_CAMEL.sub("_", name)):
        word = word.lower()
        # "states" and "dues" count too; "ss" endings ("address") are not plurals.
        singular = word[:-1] if word.endswith("s") and not word.endswith("ss") else word
        if word in FORBIDDEN_WORDS or singular in FORBIDDEN_WORDS:
            return True
    return False


def _alias_names(field: FieldInfo) -> list[str]:
    """Every name the model may use for the field in its JSON, beside the Python name."""
    names: list[str] = []
    for alias in (field.alias, field.validation_alias, field.serialization_alias):
        names.extend(_strings_in(alias))
    return names


def _strings_in(alias: object) -> list[str]:
    if isinstance(alias, str):
        return [alias]
    if isinstance(alias, AliasPath):
        return [part for part in alias.path if isinstance(part, str)]
    if isinstance(alias, AliasChoices):
        return [text for choice in alias.choices for text in _strings_in(choice)]
    return []


def _models_in(annotation: object) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) is None:
        return []
    # list[X], X | None, Annotated[X, ...], dict[str, X]: look inside every argument.
    return [model for arg in get_args(annotation) for model in _models_in(arg)]
