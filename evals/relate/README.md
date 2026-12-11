# Relate-relevance eval

Checks how well the relate judge agrees with people. A relate explanation says what a new concept
has in common with, and how it differs from, a concept the learner already knows. The judge scores
each explanation with the same prompt the planner uses (`relate_judge@v1`). A bridge passes when
every rubric line (correct, relevant, uses the anchor) reaches the judge threshold in
`config/relate.yaml`. The report states how often that verdict matches a human rating.

## What is here

- `cases.json`: the relate cases. Each has a new concept, a familiar concept and the bridge text,
  plus a `human` field: `true` (useful), `false` (not useful) or `null` (not rated yet).
- `recordings/judge.json`: the judge's answers for every case, recorded from a live run. Not yet
  committed. Until it exists, the offline report is `pending`.

## Size and target

- Human-rated set: **12 cases**, six drafted as useful bridges and six as flawed ones (an unrelated
  anchor, a false claim, a bridge that names the anchor without using it, a reversed or garbled
  comparison). The drafts are not labels: the `human` field is the only rating that counts.
- Target: **80%** agreement over the rated cases. Judge verdict and human rating must match.
- The report also counts the two kinds of mismatch: the judge passed a bridge a person rejected,
  and the judge failed a bridge a person accepted.

## Status

- The cases are drafted, but **no person has rated them yet**, so the agreement is pending. Fill
  in `human` for each case (true or false) and run the eval again.
- No live judge run is committed. A recording needs a model key and is made with `--live`.

## Run it

```bash
cd apps/api
uv run python -m tests.evals.relate_eval                  # offline, prints the report
uv run python -m tests.evals.relate_eval --out report.md  # also write it
uv run python -m tests.evals.relate_eval --live           # needs a model key; writes recordings/judge.json
```

CI runs the offline report in the `map-eval` job. A recorded set that misses the target, or a
recording that does not judge exactly these cases, fails the job. A set with no ratings is reported
as pending and does not fail it.

## Adding a case

Add an entry to `cases.json` with a unique `id`, then re-record with `--live` (a new case has no
judgment in the recording until it is re-recorded). Keep the bridge within 600 characters, the
same limit the planner's own bridge schema uses.
