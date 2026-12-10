"""The "Known" rule that came before mastery scores. Pure: no clock, no database.

Events written then carry `config_version` "0" and one placeholder `graph_version`. Under that
rule a concept was Known when it, or a concept that depends on it, had a passed answer or an
inferred pass; "I don't know this" removed its own concept until a later pass. Nothing shows this
state any more. A rescore uses it to count the concepts a learner had as Known and that are not
Learned under the current rules.
"""

from collections.abc import Iterable, Mapping
from typing import Final
from uuid import UUID

from synapse.learning.core import knowledge

CONFIG_VERSION: Final = "0"
# Every early event has this graph version. The edges of the time were not kept.
GRAPH_VERSION: Final = 1


def known(
    events: Iterable[knowledge.Evidence], snapshots: Mapping[int, knowledge.Prerequisites]
) -> frozenset[UUID]:
    """The concepts the old rule calls Known after these events, in `seq` order."""
    result: set[UUID] = set()
    for event in sorted(events, key=lambda e: e.seq):
        if knowledge.clears(event):
            result.discard(event.concept_id)
        elif knowledge.counts_as_pass(event):
            result.add(event.concept_id)
            result |= knowledge.prerequisite_closure(
                event.concept_id, snapshots[event.graph_version]
            )
    return frozenset(result)
