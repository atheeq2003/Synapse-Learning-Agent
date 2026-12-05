"""Fixture LLM answers and fake embeddings for the topic routes, put on a running test app."""

import itertools
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import FastAPI

from synapse.graph.service import ConceptWriter
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.llm.adapters.base import Completion, LlmRequest
from synapse.platform.llm.adapters.fixture import FixtureAdapter
from synapse.platform.llm.prompts import DEFAULT_ROOT
from tests.llm import FakeRecorder, gateway

ALLOWED = json.dumps({"allowed": True, "category": "allowed"})


def answers(*names: str, policy: str = ALLOWED, same_idea: bool = False) -> dict[str, str]:
    """Fixture answers: the policy verdict, the named senses and the dedup confirmation."""
    senses = [{"name": n, "description": f"About {n}"} for n in names]
    return {
        "topic_policy@v1": policy,
        "topic_normalise@v1": json.dumps({"senses": senses}),
        "concept_match@v1": json.dumps({"same_idea": same_idea}),
        "tutor_reply@v2": "A derivative is a rate of change. Try one: what is d/dx of x^2?",
    }


def unique(base: str) -> str:
    """A name no other test has stored (the shared graph outlives a test)."""
    return f"{base} {uuid4().hex[:8]}"


class RecordingAdapter(FixtureAdapter):
    """A fixture adapter that remembers which prompts were asked."""

    def __init__(self, responses: Mapping[str, str]) -> None:
        super().__init__(responses)
        self.asked: list[str] = []

    async def complete(self, request: LlmRequest) -> Completion:
        self.asked.append(request.prompt_id)
        return await super().complete(request)


# One counter for the whole run: concepts left by earlier tests never share an axis with new ones.
_AXES = itertools.count()


class OrthogonalEmbedder:
    """Every distinct text gets its own axis, so no two concepts are ever near neighbours."""

    model = "fake"
    dim = EMBEDDING_DIM

    def __init__(self) -> None:
        self._axes: dict[str, int] = {}

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            axis = self._axes.setdefault(text, next(_AXES) % EMBEDDING_DIM)
            vector = [0.0] * EMBEDDING_DIM
            vector[axis % EMBEDDING_DIM] = 1.0
            vectors.append(vector)
        return vectors


def install(
    app: FastAPI, responses: Mapping[str, str] | None = None, embedder: Any = None
) -> RecordingAdapter:
    """Replace the app's gateway and concept writer (the real ones need a provider key and the
    embedding model). Call after the app started."""
    adapter = RecordingAdapter(responses if responses is not None else answers(unique("Topic")))
    llm = gateway(DEFAULT_ROOT, FakeRecorder(), adapter)
    app.state.gateway = llm
    app.state.concepts = ConceptWriter(
        app.state.content_database,
        embedder or OrthogonalEmbedder(),
        llm,
        lambda: datetime.now(UTC),
    )
    return adapter
