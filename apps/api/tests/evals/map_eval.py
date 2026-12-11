"""The map-quality eval runner: score generated maps against the frozen reference graphs.

Offline (the default, and the only path CI uses): scores the recorded fixtures in
`evals/map_quality/fixtures/`, needs no network and no key. A topic with no recording for both
systems is reported `pending` and is left out of the headline; nothing is scored for it.
Live (manual, optional): `--live`
asks the real `large` model, once with the Synapse prompt and once with the plain baseline prompt
(the same model), and scores those. Either way a report is written that records the prompt
version, the model and the date for every score.

    uv run python -m tests.evals.map_eval                  # offline, prints the report
    uv run python -m tests.evals.map_eval --out report.md  # also write it
    uv run python -m tests.evals.map_eval --live           # needs ANTHROPIC_API_KEY
"""

import argparse
import asyncio
import json
import sys
from collections import deque
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from synapse.graph.core.map_metrics import GeneratedMap, Reference, Scores, score
from synapse.graph.core.personal_map import BaseMap, BaseNode, Calibration, PrivateExtensions
from synapse.graph.core.personal_map import personal_map as build_personal_map

ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "map_quality"
TOPICS: Final = (
    "rnn",
    "gradient-descent",
    "sql-joins",
    "transformers",
    "personal-finance-basics",
    "music-theory",
)
SYSTEMS: Final = ("synapse", "baseline")

System = Literal["synapse", "baseline"]


class Fixture(BaseModel):
    """A recorded generator output: what ran, then the map it produced."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    system: System
    topic: str
    prompt: str
    model: str
    recorded_on: str
    origin: str
    map: GeneratedMap


@dataclass(frozen=True, slots=True)
class Row:
    """One topic and system. `scores` is None while the topic has no recording (`pending`)."""

    topic: str
    system: System
    prompt: str
    model: str
    date: str
    scores: Scores | None


def load_reference(topic: str, root: Path = ROOT) -> Reference:
    return Reference.model_validate_json((root / f"{topic}.json").read_text("utf-8"))


def load_fixture(topic: str, system: str, root: Path = ROOT) -> Fixture:
    return Fixture.model_validate_json(
        (root / "fixtures" / f"{topic}.{system}.json").read_text("utf-8")
    )


def has_recording(topic: str, system: str, root: Path = ROOT) -> bool:
    return (root / "fixtures" / f"{topic}.{system}.json").exists()


def recorded_topics(root: Path = ROOT) -> tuple[str, ...]:
    """Topics with a recording for both systems, in TOPICS order."""
    return tuple(t for t in TOPICS if all(has_recording(t, s, root) for s in SYSTEMS))


def score_fixtures(root: Path = ROOT) -> list[Row]:
    """One row per topic and system, in TOPICS order. Unrecorded pairs come back `pending`."""
    rows: list[Row] = []
    for topic in TOPICS:
        ref = load_reference(topic, root)
        for system in SYSTEMS:
            if not has_recording(topic, system, root):
                prompt = "map_prerequisites@v1" if system == "synapse" else "map_baseline@v1"
                rows.append(Row(topic, system, prompt, "pending", "pending", None))
                continue
            fx = load_fixture(topic, system, root)
            rows.append(
                Row(topic, fx.system, fx.prompt, fx.model, fx.recorded_on, score(ref, fx.map))
            )
    return rows


def headline(rows: list[Row]) -> str:
    """Synapse against the baseline on essential recall, over the topics recorded for both."""
    by_topic: dict[str, dict[str, Row]] = {}
    for r in rows:
        by_topic.setdefault(r.topic, {})[r.system] = r
    both = [
        (t, pair["synapse"], pair["baseline"])
        for t, pair in by_topic.items()
        if pair["synapse"].scores is not None and pair["baseline"].scores is not None
    ]
    wins = [
        t
        for t, syn, base in both
        if syn.scores is not None
        and base.scores is not None
        and syn.scores.essential_recall > base.scores.essential_recall
    ]
    return (
        f"Synapse beats the baseline on essential recall for {len(wins)} of {len(both)} "
        f"recorded topics ({len(TOPICS)} topics in all; the target is at least 5 of 6)."
    )


def render(rows: list[Row], *, mode: str, today: date) -> str:
    """The report: one table, then what each map missed."""
    lines = [
        "# Map-quality eval",
        "",
        f"Mode: **{mode}**. Report date: {today.isoformat()}.",
        "",
        "| topic | system | prompt | model | run date | essential recall | node precision "
        "| order correctness | acyclic |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s = r.scores
        if s is None:
            lines.append(
                f"| {r.topic} | {r.system} | {r.prompt} | pending | pending | pending | pending "
                "| pending | pending |"
            )
            continue
        lines.append(
            f"| {r.topic} | {r.system} | {r.prompt} | {r.model} | {r.date} | "
            f"{s.essential_recall:.2f} | {s.node_precision:.2f} | {s.order_correctness:.2f} | "
            f"{'yes' if s.acyclic else 'NO'} |"
        )
    lines += ["", headline(rows), "", "## Missing essential concepts", ""]
    for r in rows:
        if r.scores is None:
            lines.append(f"- {r.topic} / {r.system}: pending (no recording)")
            continue
        missing = ", ".join(r.scores.missing_essential) or "none"
        lines.append(f"- {r.topic} / {r.system}: {missing}")
    return "\n".join(lines) + "\n"


# ---- personalisation ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PersonalisationResult:
    topic: str
    profile: str
    problems: tuple[str, ...]


def _uid(topic: str, concept_id: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"synapse-eval/{topic}/{concept_id}")


def _depths(ref: Reference) -> dict[str, int]:
    """Distance of each concept from the root, following edges backwards."""
    root = next(c.id for c in ref.concepts if c.root)
    before: dict[str, list[str]] = {}
    for a, b in ref.edges:
        before.setdefault(b, []).append(a)
    depth = {root: 0}
    queue = deque([root])
    while queue:
        current = queue.popleft()
        for a in before.get(current, ()):
            if a not in depth:
                depth[a] = depth[current] + 1
                queue.append(a)
    return depth


def check_profile(topic: str, ref: Reference, name: str, known: list[str]) -> list[str]:
    """Run `personal_map` for one synthetic learner; return what went wrong (empty = pass).

    Known concepts must be left out of the path and hidden; every unknown concept, including
    those that depend on a known one, must stay on the path; the path must still respect the
    reference edges among its members.
    """
    depth = _depths(ref)
    root_id = next(c.id for c in ref.concepts if c.root)
    nodes = [BaseNode(_uid(topic, c.id), depth[c.id], i) for i, c in enumerate(ref.concepts)]
    edges = [(_uid(topic, a), _uid(topic, b)) for a, b in ref.edges]
    result = build_personal_map(
        BaseMap(_uid(topic, root_id), nodes, edges),
        PrivateExtensions(),
        {_uid(topic, k): "learned" for k in known},
        Calibration(shown_depth=max(depth.values())),
        datetime(2026, 12, 5, tzinfo=UTC),
    )
    problems: list[str] = []
    on_path = {cid for cid in (c.id for c in ref.concepts) if _uid(topic, cid) in set(result.path)}
    left_in = sorted(on_path & set(known))
    if left_in:
        problems.append(f"known concepts left on the path: {left_in}")
    should_stay = {c.id for c in ref.concepts} - set(known) - {root_id}
    dropped = sorted(should_stay - on_path)
    if dropped:
        problems.append(f"unknown concepts dropped from the path: {dropped}")
    place = {u: i for i, u in enumerate(result.path)}
    for a, b in ref.edges:
        ua, ub = _uid(topic, a), _uid(topic, b)
        if ua in place and ub in place and place[ua] > place[ub]:
            problems.append(f"{a} comes after {b} on the path")
    if result.known_hidden != len(set(known) - {root_id}):
        problems.append(f"known_hidden is {result.known_hidden}, expected {len(set(known))}")
    return problems


def run_personalisation(root: Path = ROOT) -> list[PersonalisationResult]:
    profiles: dict[str, list[dict[str, Any]]] = json.loads(
        (root / "profiles.json").read_text("utf-8")
    )
    out: list[PersonalisationResult] = []
    for topic in TOPICS:
        ref = load_reference(topic, root)
        for profile in profiles[topic]:
            problems = check_profile(topic, ref, profile["name"], profile["known"])
            out.append(PersonalisationResult(topic, profile["name"], tuple(problems)))
    return out


def render_personalisation(results: list[PersonalisationResult]) -> str:
    lines = ["", "## Personalisation", "", "| topic | profile | result |", "|---|---|---|"]
    for r in results:
        lines.append(f"| {r.topic} | {r.profile} | {'pass' if not r.problems else 'FAIL'} |")
    return "\n".join(lines) + "\n"


# ---- command line ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="map_eval", description=__doc__)
    parser.add_argument("--live", action="store_true", help="ask a real model (manual, optional)")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    if args.live:
        from tests.evals.map_live import score_live  # only a live run needs it

        rows = asyncio.run(score_live(ROOT))
        mode = "live"
    else:
        rows = score_fixtures()
        mode = "offline (recorded fixtures)"
    problems = run_personalisation()
    report = render(rows, mode=mode, today=datetime.now(UTC).date())
    report += render_personalisation(problems)
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    broken = any(r.scores is not None and not r.scores.acyclic for r in rows) or any(
        p.problems for p in problems
    )
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
