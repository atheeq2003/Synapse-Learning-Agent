"""The relate-relevance eval: how often the relate judge agrees with human ratings, against 80%.

The cases are `evals/relate/cases.json`: each one is a new concept, a familiar concept, and the
bridge text a relate explanation would show. A person rates the bridge useful or not in the
`human` field; a case with no rating is `null` and is not scored. The judge is the planner's own
prompt (`relate_judge@v1`), and a bridge passes when every rubric line reaches the threshold in
`config/relate.yaml`.

Offline (the default, and the only path CI uses): reads the recorded judgments in
`evals/relate/recordings/judge.json`, needs no network and no key. With no recording the report is
`pending` and nothing is scored. A recording that does not judge exactly the cases fails, and a
recorded set that misses the target fails. Live (manual, optional): `--live` asks the real `small`
model to judge every case and writes the recording.

    uv run python -m tests.evals.relate_eval                  # offline, prints the report
    uv run python -m tests.evals.relate_eval --out report.md  # also write it
    uv run python -m tests.evals.relate_eval --live           # needs a model key
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.platform.llm.gateway import LlmGateway, build_gateway
from synapse.platform.settings import load_settings
from synapse.tutor import config as relate_config
from synapse.tutor.core.relate import passes
from synapse.tutor.core.relate_agreement import TARGET, Agreement, judge_agreement
from synapse.tutor.relate.graph import JUDGE
from synapse.tutor.relate.schemas import Judge

ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "relate"
RECORDING: Final = "judge.json"


class RelateCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,60}$")
    concept: str = Field(min_length=1, max_length=200)
    anchor: str = Field(min_length=1, max_length=200)
    bridge: str = Field(min_length=1, max_length=600)
    human: bool | None = None  # True: useful. False: not useful. None: not rated yet.


class CaseSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str
    cases: list[RelateCase] = Field(min_length=1)

    @model_validator(mode="after")
    def _ids_are_unique(self) -> "CaseSet":
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("case ids are not unique")
        return self


class JudgeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str
    judge: Judge


class JudgeRecording(BaseModel):
    """What the judge returned for every case, and how it was run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_id: str
    model: str
    recorded_on: str
    origin: str
    judgments: list[JudgeRecord]


@dataclass(frozen=True, slots=True)
class EvalResult:
    cases: int
    rated: int
    agreement: Agreement | None
    recorded: bool
    problems: list[str] = field(default_factory=list)


def load_cases(root: Path = ROOT) -> list[RelateCase]:
    return CaseSet.model_validate_json((root / "cases.json").read_text("utf-8")).cases


def load_recording(root: Path = ROOT) -> JudgeRecording | None:
    path = root / "recordings" / RECORDING
    if not path.exists():
        return None
    return JudgeRecording.model_validate_json(path.read_text("utf-8"))


def score(
    cases: list[RelateCase], recording: JudgeRecording | None, threshold: float
) -> EvalResult:
    """Agreement over the rated cases. With no recording nothing is scored (pending). A recording
    must judge exactly the cases: a missing, unknown or repeated case is a problem, and nothing is
    scored for a recording with a problem."""
    rated = [case for case in cases if case.human is not None]
    if recording is None:
        return EvalResult(len(cases), len(rated), None, recorded=False)

    problems: list[str] = []
    if recording.prompt_id != JUDGE:
        problems.append(f"recorded with {recording.prompt_id}, the eval judges with {JUDGE}")
    wanted = {case.id for case in cases}
    judged: dict[str, Judge] = {}
    for record in recording.judgments:
        if record.case_id in judged:
            problems.append(f"{record.case_id}: judged twice")
        judged[record.case_id] = record.judge
    unknown = sorted(set(judged) - wanted)
    if unknown:
        problems.append(f"unknown case ids: {', '.join(unknown)}")
    missing = sorted(wanted - set(judged))
    if missing:
        problems.append(f"not judged: {', '.join(missing)}")
    if problems:
        return EvalResult(len(cases), len(rated), None, recorded=True, problems=problems)

    pairs = [
        (passes(judged[case.id].rubric(), threshold), case.human)
        for case in rated
        if case.human is not None
    ]
    # No rated case is pending, not a zero rate.
    agreement = judge_agreement(pairs) if pairs else None
    return EvalResult(len(cases), len(rated), agreement, recorded=True)


def failures(result: EvalResult, target: float = TARGET) -> list[str]:
    """Problems with the recording, and a recorded agreement below the target. A pending set never
    fails, and neither does a set with no rated case."""
    out = list(result.problems)
    if result.agreement is not None and result.agreement.meets(target) is False:
        out.append(f"agreement {result.agreement.rate:.2f} is below {target}")
    return out


def render(
    result: EvalResult,
    *,
    mode: str,
    today: str,
    threshold: float,
    model: str,
    target: float = TARGET,
) -> str:
    lines = [
        "# Relate-relevance eval",
        "",
        f"Mode: **{mode}**. Report date: {today}. Judge: `{JUDGE}`, model `{model}`. "
        f"Judge threshold per rubric line: {threshold:.2f}. Target agreement: {target:.0%}.",
        "",
        f"Cases: {result.cases}. Human-rated: {result.rated}.",
        "",
    ]
    if result.problems:
        lines += ["The recording cannot be scored:", ""]
        lines += [f"- {item}" for item in result.problems]
    elif not result.recorded or result.agreement is None:
        lines.append("Agreement: **pending** (no judged, human-rated cases yet).")
    else:
        a = result.agreement
        met = "yes" if a.meets(target) else "NO"
        lines += [
            "| rated cases | judge agrees | rate | meets target "
            "| judge passed, human did not | judge failed, human did |",
            "|---|---|---|---|---|---|",
            f"| {a.total} | {a.agree} of {a.total} | {a.rate:.2f} | {met} "
            f"| {a.false_passes} | {a.false_fails} |",
        ]
    bad = failures(result, target)
    lines += ["", "## Failures", ""]
    lines += [f"- {item}" for item in bad] or ["- none"]
    return "\n".join(lines) + "\n"


async def record_live(gateway: LlmGateway, root: Path = ROOT) -> Path:
    """Ask the real judge for every case and write the recording. The gateway is passed in so
    tests can use the fixture adapter."""
    cases = load_cases(root)
    model = gateway.config.roles["small"].model
    judgments: list[JudgeRecord] = []
    for case in cases:
        answer = await gateway.structured(
            Judge,
            JUDGE,
            {"concept": case.concept, "anchor": case.anchor, "bridge": case.bridge},
        )
        judgments.append(JudgeRecord(case_id=case.id, judge=answer.value))
    recording = JudgeRecording(
        prompt_id=JUDGE,
        model=model,
        recorded_on=datetime.now(UTC).date().isoformat(),
        origin="live run of the relate judge on the eval cases",
        judgments=judgments,
    )
    target = root / "recordings" / RECORDING
    target.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the target and rename, so an interrupted run never leaves a half-written file.
    partial = target.with_suffix(".json.partial")
    partial.write_text(json.dumps(recording.model_dump(mode="json"), indent=2) + "\n", "utf-8")
    partial.replace(target)
    return target


async def _live() -> Path:
    gateway = build_gateway(load_settings())
    try:
        return await record_live(gateway)
    finally:
        await gateway.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relate_eval", description=__doc__)
    parser.add_argument("--live", action="store_true", help="ask a real model and record")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    if args.live:
        asyncio.run(_live())
    threshold = relate_config.load().judge_threshold
    recording = load_recording()
    result = score(load_cases(), recording, threshold)
    mode = "live recording" if args.live else "offline (recorded judgments)"
    report = render(
        result,
        mode=mode,
        today=datetime.now(UTC).date().isoformat(),
        threshold=threshold,
        model=recording.model if recording else "none recorded",
    )
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    return 1 if failures(result) else 0


if __name__ == "__main__":
    raise SystemExit(main())
