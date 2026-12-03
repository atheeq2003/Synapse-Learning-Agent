"""Cycle rules for the prerequisite graph. Pure: the graph is passed in, nothing is read."""

from collections.abc import Hashable, Iterable, Mapping


def would_close_cycle[N: Hashable](graph: Mapping[N, Iterable[N]], edge: tuple[N, N]) -> bool:
    """True when adding `edge` (source is a prerequisite of target) would make a loop.

    `graph` maps a concept to the concepts it is a prerequisite of. The edge closes a loop when
    it points at itself or when a path already runs from its target back to its source.
    """
    source, target = edge
    if source == target:
        return True
    seen = {target}
    stack = [target]
    while stack:
        for following in graph.get(stack.pop(), ()):
            if following == source:
                return True
            if following not in seen:
                seen.add(following)
                stack.append(following)
    return False


def acyclic_subset[N: Hashable](
    edges: Iterable[tuple[N, N]],
) -> tuple[list[tuple[N, N]], list[tuple[N, N]]]:
    """Keep edges in the order given, dropping each one that would close a loop with those kept.

    Returns `(kept, dropped)`. Duplicates of a kept edge are kept once (the second is not a loop
    and is reported in neither list).
    """
    graph: dict[N, set[N]] = {}
    kept: list[tuple[N, N]] = []
    dropped: list[tuple[N, N]] = []
    for edge in edges:
        source, target = edge
        if target in graph.get(source, ()):
            continue
        if would_close_cycle(graph, edge):
            dropped.append(edge)
            continue
        graph.setdefault(source, set()).add(target)
        kept.append(edge)
    return kept, dropped
