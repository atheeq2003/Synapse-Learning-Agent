"""Output schemas hold content only: no field may carry state, mastery, a due date or "learned".

The model writes content and rubric results; code decides everything about the learner. The check
walks nested models, so a forbidden field cannot hide in a sub-model, list or union.
"""

from typing import Final, get_args, get_origin

from pydantic import BaseModel

# A field is refused when any word in its name (split on `_`) is one of these.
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
    for name, field in model.model_fields.items():
        path = f"{prefix}{name}"
        if FORBIDDEN_WORDS.intersection(name.lower().split("_")):
            found.append(path)
        for nested in _models_in(field.annotation):
            _walk(nested, f"{path}.", seen, found)


def _models_in(annotation: object) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) is None:
        return []
    # list[X], X | None, Annotated[X, ...], dict[str, X]: look inside every argument.
    return [model for arg in get_args(annotation) for model in _models_in(arg)]
