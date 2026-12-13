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

Before and after: `evals/relate/baseline.json` stores the stored version (the config version, a
digest of its values, a digest of each relate prompt file, and the agreement it scored). Every run
compares the current agreement with that stored rate and fails when it is lower. A change to the
values in `config/relate.yaml` must bump `config_version`, and a relate prompt file that already
exists must never be edited: a new version is a new file. `--record-baseline` stores the current
version and its agreement once a change is accepted.

    uv run python -m tests.evals.relate_eval                  # offline, prints the report
    uv run python -m tests.evals.relate_eval --out report.md  # also write it
    uv run python -m tests.evals.relate_eval --live           # needs a model key
    uv run python -m tests.evals.relate_eval --record-baseline  # store the current version
"""

import argparse
import asyncio
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.platform.llm.gateway import LlmGateway, build_gateway
from synapse.platform.llm.prompts import DEFAULT_ROOT, parse_prompt_id
from synapse.platform.settings import load_settings
from synapse.tutor import config as relate_config
from synapse.tutor.core.relate import passes
from synapse.tutor.core.relate_agreement import (
    TARGET,
    Agreement,
    Change,
    compare,
    judge_agreement,
)
from synapse.tutor.relate.graph import BRIDGE, CHOOSE, JUDGE
from synapse.tutor.relate.schemas import Judge

ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "relate"
RECORDING: Final = "judge.json"
BASELINE: Final = "baseline.json"
# The relate prompts a version is made of. A change to any of them is a new version file.
PROMPTS: Final = (CHOOSE, BRIDGE, JUDGE)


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


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """The relate version in use: its config version, a digest of the config values (the version
    number left out), and a digest of each relate prompt file, keyed by prompt id."""

    config_version: int
    config_digest: str
    prompts: dict[str, str]


class Baseline(BaseModel):
    """The stored version and the agreement it scored. `agree` and `total` are both None while the
    version has no rated, judged cases yet (pending)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    config_version: int = Field(ge=1)
    config_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompts: dict[str, str]
    recorded_on: str = Field(min_length=1)
    agree: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _agreement_is_whole(self) -> "Baseline":
        if (self.agree is None) != (self.total is None):
            raise ValueError("agree and total are both set or both empty")
        if self.agree is not None and self.total is not None and self.agree > self.total:
            raise ValueError("agree is more than total")
        return self

    @property
    def rate(self) -> float | None:
        if self.agree is None or not self.total:
            return None
        return self.agree / self.total


def load_cases(root: Path = ROOT) -> list[RelateCase]:
    return CaseSet.model_validate_json((root / "cases.json").read_text("utf-8")).cases


def load_recording(root: Path = ROOT) -> JudgeRecording | None:
    path = root / "recordings" / RECORDING
    if not path.exists():
        return None
    return JudgeRecording.model_validate_json(path.read_text("utf-8"))


def load_baseline(root: Path = ROOT) -> Baseline | None:
    path = root / BASELINE
    if not path.exists():
        return None
    return Baseline.model_validate_json(path.read_text("utf-8"))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(
    config_file: Path = relate_config.DEFAULT_FILE, prompt_root: Path = DEFAULT_ROOT
) -> Fingerprint:
    """The version in use right now, read from the config file and the prompt files. Pure of the
    eval: it reads files and nothing else."""
    config = relate_config.load(config_file)
    values = config.model_dump(mode="json", exclude={"config_version"})
    digest = _digest(json.dumps(values, sort_keys=True).encode("utf-8"))
    prompts: dict[str, str] = {}
    for prompt_id in PROMPTS:
        name, version = parse_prompt_id(prompt_id)
        path = prompt_root / name / f"v{version}.md"
        prompts[prompt_id] = _digest(path.read_bytes())
    return Fingerprint(config.config_version, digest, prompts)


def _prompt_digest(prompt_root: Path, prompt_id: str) -> str | None:
    name, version = parse_prompt_id(prompt_id)
    path = prompt_root / name / f"v{version}.md"
    return _digest(path.read_bytes()) if path.exists() else None


def version_problems(
    baseline: Baseline, current: Fingerprint, prompt_root: Path = DEFAULT_ROOT
) -> list[str]:
    """Changes that were not made as a new version. The config values changed but the config
    version did not; a prompt version the baseline holds was edited in place or removed. Every
    stored prompt version is checked on disk, whether or not the code still uses it. A prompt
    version the baseline does not hold yet is a new version and is fine."""
    problems: list[str] = []
    if (
        current.config_digest != baseline.config_digest
        and current.config_version == baseline.config_version
    ):
        problems.append(
            f"config/relate.yaml values changed but config_version is still "
            f"{baseline.config_version}: bump config_version so the change is a new version"
        )
    for prompt_id, stored in baseline.prompts.items():
        digest = _prompt_digest(prompt_root, prompt_id)
        if digest is None:
            problems.append(f"{prompt_id} is missing: a released prompt version is never removed")
        elif digest != stored:
            problems.append(
                f"{prompt_id} changed in place: a prompt change is a new file (a new version)"
            )
    return problems


def regression(result: EvalResult, baseline: Baseline | None) -> Change:
    """The change from the stored agreement to this run's. Pending when either side has no
    rate."""
    before = baseline.rate if baseline is not None else None
    after = result.agreement.rate if result.agreement is not None else None
    return compare(before, after)


def baseline_for(result: EvalResult, current: Fingerprint, *, recorded_on: str) -> Baseline:
    """The stored version for the current files, with this run's agreement. Refuses a recording
    with problems or with no rated case: storing an empty rate would erase the stored rate and
    switch the drop rule off for the next change."""
    if result.problems:
        raise ValueError("the recording cannot be scored, so it cannot be stored as a baseline")
    agreement = result.agreement
    if agreement is None:
        raise ValueError("no rated cases in the recording, so there is no rate to store")
    return Baseline(
        config_version=current.config_version,
        config_digest=current.config_digest,
        prompts=current.prompts,
        recorded_on=recorded_on,
        agree=agreement.agree,
        total=agreement.total,
    )


def write_baseline(baseline: Baseline, root: Path = ROOT) -> Path:
    target = root / BASELINE
    target.write_text(json.dumps(baseline.model_dump(mode="json"), indent=2) + "\n", "utf-8")
    return target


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


def failures(
    result: EvalResult,
    target: float = TARGET,
    *,
    change: Change | None = None,
    issues: Sequence[str] = (),
) -> list[str]:
    """Problems with the recording, a recorded agreement below the target, a drop from the stored
    version, and changes not made as a new version. A pending set never fails, and neither does a
    set with no rated case or a version with no stored rate."""
    out = [*result.problems, *issues]
    if result.agreement is not None and result.agreement.meets(target) is False:
        out.append(f"agreement {result.agreement.rate:.2f} is below {target}")
    if change is not None and change.status == "dropped":
        out.append(
            f"agreement dropped from {change.before:.2f} (stored) to {change.after:.2f} (this run)"
        )
    return out


def _before_after(
    baseline: Baseline | None,
    current: Fingerprint,
    result: EvalResult,
    change: Change,
    issues: Sequence[str],
) -> list[str]:
    stored = (
        f"config v{baseline.config_version}, recorded {baseline.recorded_on}, "
        f"agreement {_rate_text(baseline.rate, baseline.agree, baseline.total)}"
        if baseline is not None
        else "none stored"
    )
    agreement = result.agreement
    now = _rate_text(
        agreement.rate if agreement else None,
        agreement.agree if agreement else None,
        agreement.total if agreement else None,
    )
    lines = [
        "",
        "## Before and after",
        "",
        "| version | config | prompts | agreement |",
        "|---|---|---|---|",
        f"| before (stored) | {stored} | "
        f"{_prompt_text(baseline.prompts if baseline else {})} | "
        f"{_rate_text(baseline.rate, baseline.agree, baseline.total) if baseline else 'none'} |",
        f"| after (this run) | config v{current.config_version} | "
        f"{_prompt_text(current.prompts)} | {now} |",
        "",
        f"Change: **{change.status}**.",
    ]
    if issues:
        lines += ["", "The version was not changed as a new version:", ""]
        lines += [f"- {item}" for item in issues]
    return lines


def _rate_text(rate: float | None, agree: int | None, total: int | None) -> str:
    if rate is None or agree is None or total is None:
        return "pending"
    return f"{rate:.2f} ({agree} of {total})"


def _prompt_text(prompts: Mapping[str, str]) -> str:
    return ", ".join(sorted(prompts)) if prompts else "none"


def render(
    result: EvalResult,
    *,
    mode: str,
    today: str,
    threshold: float,
    model: str,
    target: float = TARGET,
    baseline: Baseline | None = None,
    current: Fingerprint | None = None,
    change: Change | None = None,
    issues: Sequence[str] = (),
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
    if current is not None and change is not None:
        lines += _before_after(baseline, current, result, change, issues)
    bad = failures(result, target, change=change, issues=issues)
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
    parser.add_argument(
        "--record-baseline",
        action="store_true",
        help="store the current version and this run's agreement as the baseline",
    )
    args = parser.parse_args(argv)
    if args.live:
        asyncio.run(_live())
    threshold = relate_config.load().judge_threshold
    recording = load_recording()
    result = score(load_cases(), recording, threshold)
    today = datetime.now(UTC).date().isoformat()
    current = fingerprint()
    baseline = load_baseline()
    issues = version_problems(baseline, current) if baseline is not None else []
    change = regression(result, baseline)
    mode = "live recording" if args.live else "offline (recorded judgments)"
    report = render(
        result,
        mode=mode,
        today=today,
        threshold=threshold,
        model=recording.model if recording else "none recorded",
        baseline=baseline,
        current=current,
        change=change,
        issues=issues,
    )
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    if args.record_baseline:
        # A drop or an unversioned change is never stored as the new baseline.
        if change.status == "dropped" or issues:
            reason = "the agreement dropped" if change.status == "dropped" else issues[0]
            sys.stderr.write(f"not stored: {reason}\n")
            return 1
        try:
            stored = baseline_for(result, current, recorded_on=today)
        except ValueError as error:
            sys.stderr.write(f"not stored: {error}\n")
            return 1
        write_baseline(stored)
        sys.stdout.write(f"stored baseline: config v{stored.config_version}\n")
        return 0
    return 1 if failures(result, change=change, issues=issues) else 0


if __name__ == "__main__":
    raise SystemExit(main())
