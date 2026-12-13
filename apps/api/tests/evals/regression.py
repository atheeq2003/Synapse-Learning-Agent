"""The regression rule for the live evals: a run fails only when a topic's mean score drops below
the stored baseline by more than the tolerance.

Pure: no network, no files, no clock. The runner in `live_eval.py` does the I/O.

A topic is judged on the mean of its samples (exactly `samples` of them, three by default):

- no baseline for the topic: `pending`, never a failure;
- a sample count other than the baseline's: `incomplete`, a failure (the run did not measure it);
- a mean below the baseline minus the tolerance on any metric: `regressed`, a failure;
- otherwise `ok`. Improvements and small drops pass.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

METRICS: Final = ("essential_recall", "node_precision", "order_correctness")
SAMPLES: Final = 3
# Float slack so a drop of exactly the tolerance passes despite binary rounding.
_EPSILON: Final = 1e-9

Status = Literal["ok", "regressed", "incomplete", "pending"]


class Sample(BaseModel):
    """One generated map's scores for one topic."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    essential_recall: float = Field(ge=0, le=1)
    node_precision: float = Field(ge=0, le=1)
    order_correctness: float = Field(ge=0, le=1)

    def metric(self, name: str) -> float:
        return float(getattr(self, name))


class Baseline(BaseModel):
    """The stored scores a live run is compared with. `topics` holds the mean of the recorded
    samples per topic and metric; a topic absent from it has no baseline yet."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    recorded_on: str = Field(min_length=1)
    samples: int = Field(default=SAMPLES, ge=1, le=20)
    tolerance: float = Field(default=0.05, ge=0, le=1)
    topics: dict[str, dict[str, float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _metrics_are_known(self) -> "Baseline":
        for topic, scores in self.topics.items():
            if set(scores) != set(METRICS):
                raise ValueError(f"{topic}: baseline needs exactly the metrics {METRICS}")
            for metric, value in scores.items():
                if not 0 <= value <= 1:
                    raise ValueError(f"{topic}.{metric}: {value} is outside 0 to 1")
        return self


@dataclass(frozen=True, slots=True)
class TopicVerdict:
    topic: str
    status: Status
    means: dict[str, float] | None = None
    drops: dict[str, float] = field(default_factory=dict)  # metric -> drop beyond tolerance
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    topics: tuple[TopicVerdict, ...]

    @property
    def passed(self) -> bool:
        return not any(t.status in ("regressed", "incomplete") for t in self.topics)

    def failures(self) -> list[str]:
        out: list[str] = []
        for t in self.topics:
            if t.status == "regressed":
                out += [
                    f"{t.topic}: {metric} is {drop:.3f} below the baseline"
                    for metric, drop in t.drops.items()
                ]
            elif t.status == "incomplete":
                out.append(f"{t.topic}: {t.detail}")
        return out


def mean_of(samples: Sequence[Sample]) -> dict[str, float]:
    return {m: sum(s.metric(m) for s in samples) / len(samples) for m in METRICS}


def judge(
    baseline: Baseline,
    samples: Mapping[str, Sequence[Sample]],
    topics: Sequence[str],
) -> Verdict:
    """Judge each run topic against the baseline. `samples` maps topic to its samples."""
    verdicts: list[TopicVerdict] = []
    for topic in topics:
        if topic not in baseline.topics:
            verdicts.append(TopicVerdict(topic, "pending", detail="no baseline yet"))
            continue
        got = list(samples.get(topic, ()))
        if len(got) != baseline.samples:
            verdicts.append(
                TopicVerdict(
                    topic,
                    "incomplete",
                    detail=f"{len(got)} samples, the baseline needs {baseline.samples}",
                )
            )
            continue
        means = mean_of(got)
        stored = baseline.topics[topic]
        drops = {
            m: stored[m] - means[m]
            for m in METRICS
            if stored[m] - means[m] > baseline.tolerance + _EPSILON
        }
        status: Status = "regressed" if drops else "ok"
        verdicts.append(TopicVerdict(topic, status, means=means, drops=drops))
    return Verdict(tuple(verdicts))


def baseline_from(
    samples: Mapping[str, Sequence[Sample]],
    topics: Sequence[str],
    *,
    prompt_id: str,
    model: str,
    recorded_on: str,
    tolerance: float = 0.05,
    samples_per_topic: int = SAMPLES,
) -> Baseline:
    """A new baseline from a full live run. Refuses a run with a missing or short topic, so a
    baseline never records a partial measurement."""
    stored: dict[str, dict[str, float]] = {}
    for topic in topics:
        got = list(samples.get(topic, ()))
        if len(got) != samples_per_topic:
            raise ValueError(
                f"{topic}: {len(got)} samples, a baseline needs {samples_per_topic} per topic"
            )
        stored[topic] = {m: round(v, 6) for m, v in mean_of(got).items()}
    return Baseline(
        prompt_id=prompt_id,
        model=model,
        recorded_on=recorded_on,
        samples=samples_per_topic,
        tolerance=tolerance,
        topics=stored,
    )
