"""Route effects: what a route may do, declared on every route.

`effects("read")` goes into `openapi_extra`, so it shows in the OpenAPI document (and the
generated client) and at runtime on `request.scope["route"].openapi_extra`, where the demo
guard will read it. A unit test fails on any route that has no valid declaration.
"""

from typing import Any, Final, Literal, get_args

Effect = Literal["read", "write", "llm"]

EFFECTS_KEY: Final = "x-synapse-effects"
ALL_EFFECTS: Final[frozenset[str]] = frozenset(get_args(Effect))


def declared_effects(route: Any) -> frozenset[str]:
    """The effects a route declared, read from its `openapi_extra` (empty when it has none)."""
    extra = getattr(route, "openapi_extra", None) or {}
    declared = extra.get(EFFECTS_KEY) or []
    return frozenset(str(name) for name in declared)


def effects(*names: Effect) -> dict[str, Any]:
    """`openapi_extra` for a route: `effects("read")`, `effects("write", "llm")`."""
    if not names:
        raise ValueError("A route declares at least one effect.")
    unknown = set(names) - ALL_EFFECTS
    if unknown:
        raise ValueError(f"Unknown effects: {', '.join(sorted(unknown))}.")
    return {EFFECTS_KEY: sorted(set(names))}
