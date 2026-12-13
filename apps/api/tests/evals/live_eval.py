"""The live map eval: the real `large` model, three samples per topic, judged against a baseline.

Manual or scheduled only (it costs money and needs ANTHROPIC_API_KEY, or LLM_PROVIDER=fixture for
a dry run). CI runs it from `.github/workflows/live-evals.yml` on a pull request that touches a
prompt file or `config/llm.yaml`, and every night. The rule is in `regression.py`: a run fails only
when a topic's mean score drops below the stored baseline by more than the tolerance.

The baseline is `evals/live/baseline.json`. It starts with no topics, so every topic is pending
and nothing fails until a live run is recorded with `--update-baseline` and committed.

    uv run python -m tests.evals.live_eval --out-dir report          # judge against the baseline
    uv run python -m tests.evals.live_eval --update-baseline         # record a new baseline

Exit codes: 0 pass, 1 regression or an incomplete run, 2 no key and no fixture provider.
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from synapse.graph.core.map_metrics import score
from synapse.platform.llm.gateway import LlmGateway, build_gateway
from synapse.platform.llm.prompts import PromptStore
from synapse.platform.settings import load_settings
from tests.evals.map_eval import ROOT as MAP_ROOT
from tests.evals.map_eval import TOPICS, load_reference
from tests.evals.map_live import SYNAPSE_PROMPT, synapse_map
from tests.evals.regression import METRICS, SAMPLES, Baseline, Sample, Verdict, baseline_from, judge

LIVE_ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "live"
BASELINE_FILE: Final = "baseline.json"
REPORT_FILE: Final = "live-eval-report.md"
RESULT_FILE: Final = "live-eval-result.json"
MAP_PROMPT_NAME: Final = "map_prerequisites"


def current_map_prompt(store: PromptStore | None = None) -> str:
    """The newest version of the map prompt on disk. A pull request that adds a version is the
    one measured, so its scores are judged against the baseline before it ships."""
    versions = [
        p.meta.version for p in (store or PromptStore()).all() if p.meta.name == MAP_PROMPT_NAME
    ]
    if not versions:
        raise ValueError(f"no prompt files for {MAP_PROMPT_NAME}")
    return f"{MAP_PROMPT_NAME}@v{max(versions)}"


def load_baseline(root: Path = LIVE_ROOT) -> Baseline:
    path = root / BASELINE_FILE
    if not path.exists():
        return Baseline(prompt_id=SYNAPSE_PROMPT, model="none", recorded_on="never")
    return Baseline.model_validate_json(path.read_text("utf-8"))


def write_baseline(baseline: Baseline, root: Path = LIVE_ROOT) -> Path:
    path = root / BASELINE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(baseline.model_dump(mode="json"), indent=2) + "\n", "utf-8")
    return path


async def sample_topics(
    gateway: LlmGateway,
    topics: tuple[str, ...] = TOPICS,
    *,
    samples: int = SAMPLES,
    root: Path = MAP_ROOT,
    prompt_id: str = SYNAPSE_PROMPT,
) -> dict[str, list[Sample]]:
    """Generate `samples` Synapse maps per topic and score each against its reference graph."""
    out: dict[str, list[Sample]] = {}
    for topic in topics:
        ref = load_reference(topic, root)
        runs: list[Sample] = []
        for _ in range(samples):
            generated = await synapse_map(gateway, ref.topic, prompt_id)
            s = score(ref, generated)
            runs.append(
                Sample(
                    essential_recall=s.essential_recall,
                    node_precision=s.node_precision,
                    order_correctness=s.order_correctness,
                )
            )
        out[topic] = runs
    return out


def render(
    verdict: Verdict,
    samples: dict[str, list[Sample]],
    *,
    prompt_id: str,
    model: str,
    today: str,
    baseline: Baseline,
) -> str:
    lines = [
        "# Live map eval",
        "",
        f"Prompt: `{prompt_id}`. Model: `{model}`. Report date: {today}. "
        f"Samples per topic: {baseline.samples}. Tolerance: {baseline.tolerance:.2f}. "
        f"Baseline recorded {baseline.recorded_on} with `{baseline.prompt_id}`, "
        f"`{baseline.model}`.",
        "",
        "| topic | status | " + " | ".join(METRICS) + " |",
        "|---|---|" + "---|" * len(METRICS),
    ]
    for t in verdict.topics:
        cells = [f"{t.means[m]:.3f}" if t.means else "-" for m in METRICS]
        lines.append(f"| {t.topic} | {t.status} | " + " | ".join(cells) + " |")
    lines += ["", "## Samples", ""]
    for topic, runs in samples.items():
        for i, s in enumerate(runs, 1):
            values = ", ".join(f"{m} {s.metric(m):.3f}" for m in METRICS)
            lines.append(f"- {topic} sample {i}: {values}")
    lines += ["", "## Result", ""]
    if verdict.passed:
        lines.append("Pass: no topic regressed against the baseline.")
    else:
        lines += [f"- {item}" for item in verdict.failures()]
    return "\n".join(lines) + "\n"


def result_json(
    verdict: Verdict,
    samples: dict[str, list[Sample]],
    *,
    prompt_id: str,
    model: str,
    today: str,
) -> str:
    payload = {
        "prompt_id": prompt_id,
        "model": model,
        "date": today,
        "passed": verdict.passed,
        "topics": [
            {"topic": t.topic, "status": t.status, "means": t.means, "drops": t.drops}
            for t in verdict.topics
        ],
        "samples": {k: [s.model_dump() for s in v] for k, v in samples.items()},
    }
    return json.dumps(payload, indent=2) + "\n"


async def _run(args: argparse.Namespace) -> int:
    settings = load_settings()
    if settings.llm_provider != "fixture" and settings.anthropic_api_key is None:
        sys.stderr.write(
            "ANTHROPIC_API_KEY is not set: the live evals need it "
            "(or LLM_PROVIDER=fixture for a dry run)\n"
        )
        return 2
    prompt_id = current_map_prompt()
    gateway = build_gateway(settings)
    try:
        samples = await sample_topics(gateway, prompt_id=prompt_id)
    finally:
        await gateway.flush()

    model = gateway.config.roles["large"].model
    today = datetime.now(UTC).date().isoformat()
    previous = load_baseline()

    if args.update_baseline:
        new = baseline_from(
            samples,
            TOPICS,
            prompt_id=prompt_id,
            model=model,
            recorded_on=today,
            tolerance=previous.tolerance,
        )
        write_baseline(new)
        sys.stdout.write(f"Baseline written for {len(new.topics)} topics on {today}.\n")
        return 0

    verdict = judge(previous, samples, TOPICS)
    report = render(
        verdict, samples, prompt_id=prompt_id, model=model, today=today, baseline=previous
    )
    result = result_json(verdict, samples, prompt_id=prompt_id, model=model, today=today)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / REPORT_FILE).write_text(report, "utf-8")
    (args.out_dir / RESULT_FILE).write_text(result, "utf-8")
    sys.stdout.write(report)
    return 0 if verdict.passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="live_eval", description=__doc__)
    parser.add_argument(
        "--out-dir", type=Path, default=Path("live-eval"), help="where the report is written"
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="record this run as the new baseline instead of judging it",
    )
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
