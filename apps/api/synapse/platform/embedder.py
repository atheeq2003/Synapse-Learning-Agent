"""Local text embeddings: fastembed `BAAI/bge-small-en-v1.5` (384 dimensions, CPU, AD-9).

The model files are baked into the API and worker images at build time and are loaded with
`local_files_only`, so nothing is downloaded while the app runs. `warm_up` is the one place that
may download, and only the image build calls it.
"""

import asyncio
import os
from collections.abc import Sequence
from typing import Final, Protocol

# onnxruntime's official builds send usage events to Microsoft (the 1DS service) from the moment
# the library starts, before any call can switch them off. This variable stops them, and it must
# be set before onnxruntime is imported. Synapse sends nothing outside its stack, so it is forced
# on, not defaulted.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import onnxruntime
from fastembed import TextEmbedding

EMBEDDING_MODEL: Final = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM: Final = 384


class Embedder(Protocol):
    """What the graph needs from an embedder; tests pass a deterministic fake."""

    model: str
    dim: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def concept_text(name: str, description: str) -> str:
    """The text a concept is embedded from: `"<name>: <one-line description>"`."""
    return f"{name}: {description}" if description else name


class FastEmbedder:
    model: str = EMBEDDING_MODEL
    dim: int = EMBEDDING_DIM

    def __init__(self, cache_dir: str | None = None) -> None:
        self._cache_dir = cache_dir
        self._engine: TextEmbedding | None = None

    def _load(self) -> TextEmbedding:
        if self._engine is None:
            # onnxruntime sends its own telemetry to Microsoft unless it is turned off before the
            # first session is made. Synapse sends nothing outside its stack.
            onnxruntime.disable_telemetry_events()
            self._engine = TextEmbedding(
                EMBEDDING_MODEL, cache_dir=self._cache_dir, local_files_only=True
            )
        return self._engine

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in vector] for vector in self._load().embed(list(texts))]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector of `EMBEDDING_DIM` floats per text, computed off the event loop."""
        if not texts:
            return []
        return await asyncio.to_thread(self._embed, texts)


def warm_up(cache_dir: str | None) -> None:
    """Download the model files into `cache_dir`. Run at image build time, never at runtime."""
    TextEmbedding(EMBEDDING_MODEL, cache_dir=cache_dir)
