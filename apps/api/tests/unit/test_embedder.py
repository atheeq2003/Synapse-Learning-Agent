import asyncio
import os
import subprocess
import sys
from pathlib import Path

import onnxruntime
import pytest

from synapse.platform import embedder
from synapse.platform.embedder import (
    EMBEDDING_DIM,
    EMBEDDING_MODEL,
    FastEmbedder,
    concept_text,
)

# The model files are baked into the image (or downloaded once into `.models` for local runs).
CACHE = Path(
    os.environ.get("EMBEDDING_CACHE_DIR") or Path(__file__).resolve().parents[2] / ".models"
)
# Skipped on a machine without the files; in CI (which downloads them) a missing cache fails.
needs_model = pytest.mark.skipif(
    not CACHE.is_dir() and not os.environ.get("CI"), reason="model files are not on this machine"
)


def test_concept_text_joins_name_and_description() -> None:
    assert concept_text("Backpropagation", "how networks learn") == (
        "Backpropagation: how networks learn"
    )
    assert concept_text("Backpropagation", "") == "Backpropagation"


def test_the_pinned_model_is_the_384_dimension_one() -> None:
    assert (EMBEDDING_MODEL, EMBEDDING_DIM) == ("BAAI/bge-small-en-v1.5", 384)


def test_no_texts_need_no_model() -> None:
    assert asyncio.run(FastEmbedder("/nonexistent").embed([])) == []


@needs_model
def test_vectors_have_the_right_size_and_similar_names_are_close() -> None:
    vectors = asyncio.run(
        FastEmbedder(str(CACHE)).embed(
            ["backprop: training", "backpropagation: training", "sourdough bread: baking"]
        )
    )
    assert [len(v) for v in vectors] == [EMBEDDING_DIM] * 3

    def cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        return float(dot / (sum(x * x for x in a) ** 0.5 * sum(y * y for y in b) ** 0.5))

    assert cosine(vectors[0], vectors[1]) > cosine(vectors[0], vectors[2])


def test_onnxruntime_telemetry_is_off_before_the_model_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []
    engine = object()

    def fake_engine(*args: object, **kwargs: object) -> object:
        calls.append("model")
        return engine

    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", lambda: calls.append("off"))
    monkeypatch.setattr(embedder, "TextEmbedding", fake_engine)
    assert FastEmbedder(str(tmp_path))._load() is engine
    assert calls == ["off", "model"]


def test_importing_the_embedder_turns_onnxruntime_telemetry_off() -> None:
    # A fresh interpreter: the variable has to be set before onnxruntime is first imported.
    env = {key: value for key, value in os.environ.items() if key != "ORT_DISABLE_TELEMETRY"}
    code = "import os, synapse.platform.embedder; print(os.environ.get('ORT_DISABLE_TELEMETRY'))"
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "1"


def test_a_missing_model_fails_instead_of_downloading(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Could not load model"):
        asyncio.run(FastEmbedder(str(tmp_path)).embed(["anything"]))
