"""The quiz eval: each generated question is checked for its level and, when multiple choice, for
its key, and every failure is listed.

Offline (the default, and the only path CI uses): reads the recordings in
`evals/quiz/recordings/<topic>.json`, needs no network and no key. A concept with no recording is
`pending`. Live (manual, optional): `--live` asks the real `large` model for questions on each
concept in `evals/quiz/concepts.json`, then asks the small model to judge each one, and writes the
recordings. The judging rules are in `synapse.learning.core.quiz_quality`.

    uv run python -m tests.evals.quiz_eval                  # offline, prints the report
    uv run python -m tests.evals.quiz_eval --out report.md  # also write it
    uv run python -m tests.evals.quiz_eval --live           # needs ANTHROPIC_API_KEY
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from synapse.learning.core.generation import GeneratedQuestion, GeneratedQuestions, KeyCheck
from synapse.learning.core.quiz_quality import (
    KEY_PROMPT_ID,
    LEVEL_PROMPT_ID,
    LevelCheck,
    QuestionVerdict,
    judge_question,
)

ROOT: Final = Path(__file__).resolve().parents[4] / "evals" / "quiz"
GENERATE_PROMPT_ID: Final = "question_generate@v1"


class QuizItem(BaseModel):
    """One generated question with the judgements made on it. None means not judged."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: GeneratedQuestion
    key_check: KeyCheck | None = None
    level_check: LevelCheck | None = None


class QuizRecording(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    topic: str
    concept: str
    generate_prompt_id: str
    model: str
    recorded_on: str
    origin: str
    # A recording with no questions is a gap in the run, not a pass.
    items: list[QuizItem] = Field(min_length=1)


class ConceptSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    topic: str
    concept: str
    description: str


@dataclass(frozen=True, slots=True)
class QuizRow:
    topic: str
    concept: str
    index: int
    verdict: QuestionVerdict


@dataclass(frozen=True, slots=True)
class Pending:
    topic: str
    concept: str


def load_specs(root: Path = ROOT) -> list[ConceptSpec]:
    raw = json.loads((root / "concepts.json").read_text("utf-8"))
    return [ConceptSpec.model_validate(c) for c in raw["concepts"]]


def load_recording(topic: str, root: Path = ROOT) -> QuizRecording | None:
    path = root / "recordings" / f"{topic}.json"
    if not path.exists():
        return None
    return QuizRecording.model_validate_json(path.read_text("utf-8"))


def score_quiz(root: Path = ROOT) -> tuple[list[QuizRow], list[Pending]]:
    rows: list[QuizRow] = []
    pending: list[Pending] = []
    for spec in load_specs(root):
        recording = load_recording(spec.topic, root)
        if recording is None:
            pending.append(Pending(spec.topic, spec.concept))
            continue
        for index, item in enumerate(recording.items, start=1):
            verdict = judge_question(item.question, item.key_check, item.level_check)
            rows.append(QuizRow(spec.topic, spec.concept, index, verdict))
    return rows, pending


def failures(rows: list[QuizRow]) -> list[QuizRow]:
    return [r for r in rows if not r.verdict.passed]


def render(rows: list[QuizRow], pending: list[Pending], *, mode: str, today: str) -> str:
    bad = failures(rows)
    lines = [
        "# Quiz-quality eval",
        "",
        f"Mode: **{mode}**. Report date: {today}.",
        "",
        f"Questions checked: {len(rows)}. Passed: {len(rows) - len(bad)}. Failed: {len(bad)}.",
        "Free-text questions are checked for level only: their rubric's correctness is not judged.",
        "",
        "| topic | concept | question | level | kind | result |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        result = "pass" if r.verdict.passed else "FAIL"
        lines.append(
            f"| {r.topic} | {r.concept} | {r.index} | {r.verdict.level} | {r.verdict.kind} "
            f"| {result} |"
        )
    for p in pending:
        lines.append(f"| {p.topic} | {p.concept} | - | - | - | pending (no recording) |")
    lines += ["", "## Failures", ""]
    if not bad:
        lines.append("- none")
    for r in bad:
        lines.append(
            f"- {r.topic} / {r.concept} / question {r.index}: {'; '.join(r.verdict.failures)}"
        )
    return "\n".join(lines) + "\n"


async def record_live(root: Path = ROOT) -> list[Path]:
    """Generate questions for each concept and judge them; write one recording per topic."""
    from synapse.platform.llm.gateway import build_gateway
    from synapse.platform.settings import load_settings

    gateway = build_gateway(load_settings())
    model = gateway.config.roles["large"].model
    today = datetime.now(UTC).date().isoformat()
    written: list[Path] = []
    for spec in load_specs(root):
        generated = await gateway.structured(
            GeneratedQuestions,
            GENERATE_PROMPT_ID,
            {
                "concept": spec.concept,
                "description": spec.description,
                "existing_key_points": "none",
            },
        )
        items: list[QuizItem] = []
        for question in generated.value.questions:
            key_check: KeyCheck | None = None
            if question.kind == "mcq" and question.answer_index is not None:
                options = "\n".join(f"{i}. {o}" for i, o in enumerate(question.options))
                judged = await gateway.structured(
                    KeyCheck,
                    KEY_PROMPT_ID,
                    {
                        "concept": spec.concept,
                        "stem": question.stem,
                        "options": options,
                        "key": str(question.answer_index),
                    },
                )
                key_check = judged.value
            level = await gateway.structured(
                LevelCheck,
                LEVEL_PROMPT_ID,
                {"concept": spec.concept, "level": question.level, "stem": question.stem},
            )
            items.append(QuizItem(question=question, key_check=key_check, level_check=level.value))
        recording = QuizRecording(
            topic=spec.topic,
            concept=spec.concept,
            generate_prompt_id=GENERATE_PROMPT_ID,
            model=model,
            recorded_on=today,
            origin="live run: questions generated, then judged by the key and level prompts",
            items=items,
        )
        target = root / "recordings" / f"{spec.topic}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(recording.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8"
        )
        written.append(target)
    await gateway.flush()
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quiz_eval", description=__doc__)
    parser.add_argument("--live", action="store_true", help="ask a real model and record")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    if args.live:
        asyncio.run(record_live())
    rows, pending = score_quiz()
    mode = "live recordings" if args.live else "offline (recorded questions)"
    report = render(rows, pending, mode=mode, today=datetime.now(UTC).date().isoformat())
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    return 1 if failures(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
