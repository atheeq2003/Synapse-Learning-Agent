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

## Before and after

`baseline.json` is the stored version: the config version, a digest of the values in
`config/relate.yaml` (the version number left out), a digest of each relate prompt file
(`relate_choose`, `relate_bridge`, `relate_judge`), and the agreement it scored. Every report has a
**Before and after** table that sets the stored version beside the version in use.

- A change to a value in `config/relate.yaml` must bump `config_version`. Without the bump the run
  fails, and so does the offline CI job.
- A relate prompt file is never edited. A change is a new file (`v2.md`), and the code points at it.
  Editing an existing file in place fails the run.
- A run fails when its agreement is lower than the stored rate. A tie or a rise passes. If either
  side has no rate yet (no ratings, or no recording), the change is `pending` and does not fail.
- Once a change is accepted, store it: `uv run python -m tests.evals.relate_eval --record-baseline`.
  It refuses a dropped or unversioned change, so a worse version cannot become the new baseline.

## Run it

```bash
cd apps/api
uv run python -m tests.evals.relate_eval                  # offline, prints the report
uv run python -m tests.evals.relate_eval --out report.md  # also write it
uv run python -m tests.evals.relate_eval --live           # needs a model key; writes recordings/judge.json
uv run python -m tests.evals.relate_eval --record-baseline  # store the current version and its score
```

CI runs the offline report in the `map-eval` job on every pull request. The `live-evals` workflow
runs `--live` on a pull request that changes `config/relate.yaml`, a prompt file or the model
config, and every night; its recording is not committed. A recorded set that misses the target, a
recording that does not judge exactly these cases, a drop from the stored rate, or a version that
was not changed as a new version fails the job. A set with no ratings is reported as pending and
does not fail it. With no `ANTHROPIC_API_KEY` secret, the workflow skips the live run and shows a
warning.

## What the eval does not measure

The bridges in `cases.json` are fixed texts. The eval scores the judge on them, so a change to
`relate_bridge` (how bridges are written) or `relate_choose` (which familiar concept is picked) does
not move the score. Those changes need ratings for the bridges they produce, which this set does
not have. Candidate weights do not exist: the finder ranks candidates by similarity only.

## Adding a case

Add an entry to `cases.json` with a unique `id`, then re-record with `--live` (a new case has no
judgment in the recording until it is re-recorded). Keep the bridge within 600 characters, the
same limit the planner's own bridge schema uses.
