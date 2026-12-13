# Live map eval

Runs the map prompt against the real `large` model, three samples per topic, and fails only when
a topic's mean score drops below the stored baseline by more than the tolerance. The rule is in
`apps/api/tests/evals/regression.py`; the runner is `apps/api/tests/evals/live_eval.py`.

## When it runs

- On a pull request that changes a prompt file (`apps/api/synapse/prompts/**`) or `config/llm.yaml`.
- Every night, and by hand (`workflow_dispatch`) from `.github/workflows/live-evals.yml`.
- Pull requests from forks are skipped: the key is a CI secret and forks do not get it.
- With no `ANTHROPIC_API_KEY` secret in the repository, the job passes without calling a model and
  shows a warning. A green check then says nothing about model quality.
- It measures the newest `map_prerequisites` version on disk, so a pull request that adds a version
  is judged before it ships. The report names that version.

## The rule

For each topic, the mean of its samples is compared with the baseline, metric by metric (essential
recall, node precision, order correctness):

| Situation | Result |
|---|---|
| No baseline for the topic | pending, never a failure |
| Sample count differs from the baseline's (3) | fails: the run did not measure the topic |
| Mean below baseline minus the tolerance (0.05) on any metric | fails: regression |
| Anything else, including every improvement | passes |

Acyclicity is not in the rule: the build code rejects cycles.

## The baseline

`baseline.json` holds the prompt id, model and date it was recorded with, the tolerance, and the
per-topic means. It is committed empty: no numbers are made up. To record one, run a live pass with
a key and commit the result:

```bash
cd apps/api
ANTHROPIC_API_KEY=... uv run python -m tests.evals.live_eval --update-baseline
```

Record a new baseline only after a change is reviewed and judged better: a new prompt version
replaces the old one in the baseline, never an edit of the old one.

## Status

No baseline is recorded yet, so every topic is pending and the job passes. The job still writes the
report (prompt version, model, date and each sample's scores) as an artifact named
`live-eval-report`.
