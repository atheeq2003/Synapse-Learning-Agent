"""The optional live path of the map eval: one real `large` model, two prompts, same topics.

Manual only (it costs money and needs ANTHROPIC_API_KEY); CI never imports this. The Synapse side
expands the topic the way the map builder does, one concept at a time through `BuildState`; the
baseline side asks once for the whole map.
"""

from datetime import UTC, datetime
from pathlib import Path

from synapse.graph.core.build import BuildState, Prerequisites
from synapse.graph.core.map_metrics import BaselineMap, GeneratedMap, score
from synapse.platform.llm.gateway import LlmGateway, build_gateway
from synapse.platform.settings import load_settings
from tests.evals.map_eval import SYSTEMS, TOPICS, Row, load_reference

SYNAPSE_PROMPT = "map_prerequisites@v1"
BASELINE_PROMPT = "map_baseline@v1"
MAX_DEPTH = 3
MAX_NODES = 25


async def synapse_map(
    gateway: LlmGateway, topic: str, prompt_id: str = SYNAPSE_PROMPT
) -> GeneratedMap:
    state = BuildState(topic, MAX_DEPTH, MAX_NODES)
    while (node := state.next_to_expand()) is not None:
        known = ", ".join(n.name for n in state.nodes.values())
        answer = await gateway.structured(
            Prerequisites,
            prompt_id,
            {"topic": topic, "concept": node.name, "known": known},
        )
        for item in answer.value.prerequisites:
            state.offer(node.key, item.name, item.description)
    names = {n.key: n.name for n in state.nodes.values()}
    return GeneratedMap(
        concepts=[n.name for n in state.nodes.values()],
        edges=[(names[a], names[b]) for a, b in state.edges],
    )


async def baseline_map(gateway: LlmGateway, topic: str) -> GeneratedMap:
    answer = await gateway.structured(BaselineMap, BASELINE_PROMPT, {"topic": topic})
    return answer.value.to_generated()


async def score_live(root: Path) -> list[Row]:
    gateway = build_gateway(load_settings())
    model = gateway.config.roles["large"].model
    today = datetime.now(UTC).date().isoformat()
    rows: list[Row] = []
    for topic in TOPICS:
        ref = load_reference(topic, root)
        for system in SYSTEMS:
            make = synapse_map if system == "synapse" else baseline_map
            generated = await make(gateway, ref.topic)
            prompt = SYNAPSE_PROMPT if system == "synapse" else BASELINE_PROMPT
            rows.append(Row(topic, system, prompt, model, today, score(ref, generated)))
    return rows
