"""Fixture LLM answers and fake embeddings for the topic routes, put on a running test app."""

import hashlib
import json
import math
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
        "tutor_reply@v4": "A derivative is a rate of change. Try one: what is d/dx of x^2?",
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


def _unit_vector(text: str) -> list[float]:
    """A deterministic unit vector derived from the text. Two different texts land about 0 apart
    (random directions in EMBEDDING_DIM dimensions), far below the similarity threshold."""
    digest = b""
    counter = 0
    while len(digest) < EMBEDDING_DIM:
        digest += hashlib.sha256(f"{counter}:{text}".encode()).digest()
        counter += 1
    values = [byte - 127.5 for byte in digest[:EMBEDDING_DIM]]
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


class DistinctEmbedder:
    """Each distinct text gets its own direction, so unrelated concepts are not near neighbours,
    however many concepts earlier tests left in the shared graph. Equal texts stay equal."""

    model = "fake"
    dim = EMBEDDING_DIM

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [_unit_vector(text) for text in texts]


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
        embedder or DistinctEmbedder(),
        llm,
        lambda: datetime.now(UTC),
    )
    return adapter
