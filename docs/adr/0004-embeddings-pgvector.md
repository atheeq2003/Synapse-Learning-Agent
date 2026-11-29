# ADR 0004: Local embedding model, stored in pgvector

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Embeddings deduplicate concepts ("backprop" = "backpropagation") and find related concepts for
relate explanations. The texts are short concept names and descriptions. Self-hosted instances
should not need an extra API key.

## Decision

- Use fastembed with `BAAI/bge-small-en-v1.5` (384 dimensions, CPU). The model is baked into the
  images.
- Store vectors in Postgres with pgvector: `concepts.embedding vector(384)` with an HNSW cosine index.
- Embed only shared concepts. There are no per-user vectors in v1.
- The instance records the model name and dimension; the readiness check fails on a mismatch.
- A small LLM confirms matches above a threshold before two concepts are merged.

## Consequences

- No cost per embedding and no outside call; hosted and self-hosted run the same model.
- One database holds the graph, the memory and the vectors.
- Changing the model later needs a migration and a re-embed job (the interface allows it).

## Alternatives considered

- **Voyage AI embeddings:** strong quality, but every self-hoster would need another key and pay for it.
- **A separate vector database:** not needed for a graph of this size.
