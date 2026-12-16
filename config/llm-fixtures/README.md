# Recorded LLM replies

Answers for the `fixture` provider (`LLM_PROVIDER=fixture`): every LLM role then replies from
these files, with no key and no network. The compose smoke test runs on them, and so can a
self-hosted demo.

- `<prompt id>.txt` is the whole reply to that prompt.
- `<prompt id>.json` is keyed by the concept or topic named in the prompt: see
  `synapse/platform/llm/adapters/fixture.py`. A file may also hold an `echo` reply, in which each
  `$value` is replaced by the value named in the prompt. The topic replies use it, so any new topic
  resolves to a sense of its own name.
- `LLM_FIXTURE_LATENCY_MS` makes every reply wait first, to stand in for a model's latency (the load
  test in `infra/k6` sets it).

The replies are stand-ins, not model output. They must parse into the prompt's output schema
(`apps/api/tests/unit/test_llm_fixture_replies.py` checks that), and a concept's prerequisites
must form an acyclic map. A new prompt that the smoke flow reaches needs its file here.
