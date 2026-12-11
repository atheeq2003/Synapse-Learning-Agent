"""The grading eval: how often the grader agrees with the hand labels, per rubric, against 85%.

The labelled set is `evals/grading/labelled.json`: per rubric, answers labelled covered or missed
for each key point. Offline (the default, and the only path CI uses): reads any recorded grades in
`evals/grading/recordings/<rubric_id>.json`, needs no network and no key. A rubric with no
recording is `pending` and is not scored. A recorded rubric must meet the target, and a recording
that does not grade every labelled answer is a failure. Live (manual, optional): `--live` asks the
real `large` model to grade each labelled answer with `grade_answer@v1` and writes the recordings.

    uv run python -m tests.evals.grading_eval                  # offline, prints the report
    uv run python -m tests.evals.grading_eval --out report.md  # also write it
    uv run python -m tests.evals.grading_eval --live           # needs ANTHROPIC_API_KEY
"""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from synapse.learning.core.grading import GradeResult
from synapse.learning.core.grading_agreement import (
    TARGET,
    LabelledRubric,
    RubricAgreement,
    rubric_agreement,
)

ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "grading"
PROMPT_ID: Final = "grade_answer@v1"


class LabelledSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str
    rubrics: list[LabelledRubric]


class GradeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    answer_id: str
    grade: GradeResult


class GradingRecording(BaseModel):
    """What the grader returned for every labelled answer of one rubric, and how it was run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rubric_id: str
    prompt_id: str
    model: str
    recorded_on: str
    origin: str
    grades: list[GradeRecord]


@dataclass(frozen=True, slots=True)
class GradingRow:
    rubric_id: str
    model: str
    date: str
    agreement: RubricAgreement | None
    problem: str = ""


def load_labelled(root: Path = ROOT) -> list[LabelledRubric]:
    return LabelledSet.model_validate_json((root / "labelled.json").read_text("utf-8")).rubrics


def load_recording(rubric_id: str, root: Path = ROOT) -> GradingRecording | None:
    path = root / "recordings" / f"{rubric_id}.json"
    if not path.exists():
        return None
    return GradingRecording.model_validate_json(path.read_text("utf-8"))


def score_rubric(rubric: LabelledRubric, recording: GradingRecording) -> GradingRow:
    """Agreement for one rubric against its recording. A recording that does not cover exactly
    the labelled answers is a problem, and nothing is scored for it."""
    graded = {g.answer_id: g.grade for g in recording.grades}
    wanted = {a.id for a in rubric.answers}
    if len(graded) != len(recording.grades) or set(graded) != wanted:
        return GradingRow(
            rubric.rubric_id,
            recording.model,
            recording.recorded_on,
            None,
            "the recording does not grade exactly the labelled answers",
        )
    pairs = []
    for answer in rubric.answers:
        ids = [point.key_point_id for point in graded[answer.id].points]
        if len(set(ids)) != len(ids):
            return GradingRow(
                rubric.rubric_id,
                recording.model,
                recording.recorded_on,
                None,
                "the recording grades a key point twice in one answer",
            )
        pairs.append(
            (
                answer.labels,
                {point.key_point_id: point.result for point in graded[answer.id].points},
            )
        )
    return GradingRow(
        rubric.rubric_id,
        recording.model,
        recording.recorded_on,
        rubric_agreement(rubric.rubric_id, pairs),
    )


def score_grading(root: Path = ROOT) -> list[GradingRow]:
    rows: list[GradingRow] = []
    for rubric in load_labelled(root):
        recording = load_recording(rubric.rubric_id, root)
        if recording is None:
            rows.append(GradingRow(rubric.rubric_id, "pending", "pending", None))
        else:
            rows.append(score_rubric(rubric, recording))
    return rows


def failures(rows: list[GradingRow], target: float = TARGET) -> list[str]:
    """Recorded rubrics that miss the target or have a bad recording. Pending rubrics never fail."""
    out: list[str] = []
    for row in rows:
        if row.problem:
            out.append(f"{row.rubric_id}: {row.problem}")
        elif row.agreement is not None and row.agreement.meets(target) is False:
            out.append(f"{row.rubric_id}: agreement {row.agreement.rate:.2f} is below {target}")
    return out


def render(rows: list[GradingRow], *, mode: str, today: str) -> str:
    lines = [
        "# Grading eval",
        "",
        f"Mode: **{mode}**. Report date: {today}. Target per rubric: {TARGET:.0%}.",
        "",
        "| rubric | model | run date | agreeing key points | rate | meets target |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        if r.problem:
            lines.append(f"| {r.rubric_id} | {r.model} | {r.date} | - | - | {r.problem} |")
        elif r.agreement is None:
            lines.append(f"| {r.rubric_id} | pending | pending | - | - | pending |")
        else:
            a = r.agreement
            if a.rate is None:
                lines.append(f"| {r.rubric_id} | {r.model} | {r.date} | 0 of 0 | - | pending |")
                continue
            met = "yes" if a.meets() else "NO"
            lines.append(
                f"| {r.rubric_id} | {r.model} | {r.date} | {a.agree} of {a.total} "
                f"| {a.rate:.2f} | {met} |"
            )
    bad = failures(rows)
    lines += ["", "## Failures", ""]
    lines += [f"- {item}" for item in bad] or ["- none"]
    return "\n".join(lines) + "\n"


async def record_live(root: Path = ROOT) -> list[Path]:
    """Ask the real grader for every labelled answer and write one recording per rubric."""
    from synapse.platform.llm.gateway import build_gateway
    from synapse.platform.settings import load_settings

    gateway = build_gateway(load_settings())
    model = gateway.config.roles["large"].model
    today = datetime.now(UTC).date().isoformat()
    written: list[Path] = []
    try:
        for rubric in load_labelled(root):
            points = "\n".join(f"{p.key_point_id}: {p.text}" for p in rubric.key_points)
            grades: list[GradeRecord] = []
            for answer in rubric.answers:
                graded = await gateway.structured(
                    GradeResult,
                    PROMPT_ID,
                    {
                        "concept": rubric.concept,
                        "stem": rubric.stem,
                        "rubric": points,
                        "answer": answer.text,
                    },
                )
                grades.append(GradeRecord(answer_id=answer.id, grade=graded.value))
            recording = GradingRecording(
                rubric_id=rubric.rubric_id,
                prompt_id=PROMPT_ID,
                model=model,
                recorded_on=today,
                origin="live run of the grader on the labelled answers",
                grades=grades,
            )
            target = root / "recordings" / f"{rubric.rubric_id}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(recording.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8"
            )
            written.append(target)
    finally:
        await gateway.flush()
    return written


def main(argv: list[str] | None = None) -> int:
    import asyncio

    parser = argparse.ArgumentParser(prog="grading_eval", description=__doc__)
    parser.add_argument("--live", action="store_true", help="ask a real model and record")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    if args.live:
        asyncio.run(record_live())
    rows = score_grading()
    mode = "live recordings" if args.live else "offline (recorded grades)"
    report = render(rows, mode=mode, today=datetime.now(UTC).date().isoformat())
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    return 1 if failures(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
