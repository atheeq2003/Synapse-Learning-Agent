"""Turn the k6 summary into the latency table the docs publish.

Reads the summary JSON that scenarios.js writes (it carries the targets), prints a Markdown table
with the p95 of each latency target against its target, and exits 1 when any target is missed or
a number is missing. Standard library only, so the load-test job needs no install.

    python3 infra/k6/report.py results/summary.json [--out results/report.md] [--meta key=value ...]
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Each row: the label, the k6 metric it reads, the summary key of its target, the counter of its
# samples and what the number means. The basis is printed next to the number so no reader mistakes
# an upper bound for a measurement.
ROWS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "First map node, cached map",
        "cached_map_stream_ms",
        "cached_map_stream_ms",
        "cached_map_samples",
        "Upper bound: request to the end of the map stream",
    ),
    (
        "Topic submit to first node shown, new map",
        "new_map_submit_to_stream_end_ms",
        "new_map_submit_to_stream_end_ms",
        "new_map_samples",
        "Upper bound: submit to the end of the map stream",
    ),
    (
        "Tutor time to first token",
        "tutor_first_token_ms",
        "tutor_first_token_ms",
        "tutor_samples",
        "Upper bound: message request to the end of the reply stream",
    ),
    (
        "Non-LLM API endpoints",
        "http_req_duration{kind:api}",
        "api_non_llm_ms",
        "api_samples",
        "Exact: request duration, reads of me, topics and dashboard",
    ),
)


# Detail rows with no target of their own: the p95 of each non-LLM read, for the reader's context.
DETAIL_ROWS: tuple[tuple[str, str], ...] = (
    ("Current user (/v1/me)", "api_me_ms"),
    ("Topics list (/v1/topics)", "api_topics_ms"),
    ("Dashboard (/v1/dashboard)", "api_dashboard_ms"),
)


class ReportError(Exception):
    """The summary is missing a value the report needs."""


def p95_of(summary: dict[str, Any], metric: str) -> float:
    try:
        return float(summary["metrics"][metric]["values"]["p(95)"])
    except (KeyError, TypeError, ValueError):
        raise ReportError(f"no p(95) for {metric}") from None


def count_of(summary: dict[str, Any], counter: str) -> int:
    """How many samples a counter recorded; 0 when the run never reached it."""
    try:
        return int(summary["metrics"][counter]["values"]["count"])
    except (KeyError, TypeError, ValueError):
        return 0


def build_rows(summary: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    targets = summary.get("targets") or {}
    rows: list[dict[str, Any]] = []
    all_passed = True
    for label, metric, target_key, samples_key, basis in ROWS:
        if target_key not in targets:
            raise ReportError(f"no target for {target_key}")
        target = float(targets[target_key])
        samples = count_of(summary, samples_key)
        # No sample means the scenario never ran to its measurement: that is a miss, not a pass.
        p95 = p95_of(summary, metric) if samples > 0 else None
        passed = p95 is not None and p95 < target
        all_passed = all_passed and passed
        rows.append(
            {
                "label": label,
                "p95_ms": p95,
                "samples": samples,
                "target_ms": target,
                "passed": passed,
                "basis": basis,
            }
        )
    return rows, all_passed


def markdown(rows: list[dict[str, Any]], summary: dict[str, Any], meta: dict[str, str]) -> str:
    lines = [
        "| SLO | p95 | Target | Samples | Result | How it is measured |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]
    for row in rows:
        result = "pass" if row["passed"] else "**fail**"
        p95 = "no samples" if row["p95_ms"] is None else f"{row['p95_ms']:.0f} ms"
        lines.append(
            f"| {row['label']} | {p95} | under {row['target_ms']:.0f} ms | {row['samples']} | "
            f"{result} | {row['basis']} |"
        )
    lines += ["", "| Non-LLM read | p95 |", "| --- | ---: |"]
    for label, key in DETAIL_ROWS:
        try:
            lines.append(f"| {label} | {p95_of(summary, key):.0f} ms |")
        except ReportError:
            lines.append(f"| {label} | no samples |")
    if meta:
        lines += ["", *(f"- {key}: {value}" for key, value in meta.items())]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("summary", type=Path)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--meta", action="append", default=[], metavar="KEY=VALUE")
    args = parser.parse_args(argv)
    meta: dict[str, str] = {}
    for item in args.meta:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"--meta expects KEY=VALUE, got {item!r}", file=sys.stderr)
            return 2
        meta[key] = value
    try:
        summary = json.loads(args.summary.read_text(encoding="utf-8"))
        rows, all_passed = build_rows(summary)
    except (OSError, json.JSONDecodeError, ReportError) as error:
        print(f"report: {error}", file=sys.stderr)
        return 1
    text = markdown(rows, summary, meta)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    print("All latency targets met." if all_passed else "At least one latency target was missed.")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
