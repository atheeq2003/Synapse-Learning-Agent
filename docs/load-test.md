# Load test: the speed targets under load

Synapse makes four speed claims: a cached map shows its first node in under 3 seconds, a new topic
shows its first node in under 6 seconds from submit, the tutor's first token comes in under 2
seconds, and the non-LLM API answers in under 300 ms. This page holds the k6 load test that checks
them, the method, and the latest published results.

## Results

The latest run did **not** meet every target. The numbers below are from one Windows laptop with
Docker Desktop, not a hosted server, so they say more about that machine than about the hosted
instance. Read the table with the notes under it.

| SLO | p95 | Target | Samples | Result | How it is measured |
| --- | ---: | ---: | ---: | --- | --- |
| First map node, cached map | 1656 ms | under 3000 ms | 72 | pass | Upper bound: request to the end of the map stream |
| Topic submit to first node shown, new map | 16278 ms | under 6000 ms | 15 | fail | Upper bound: submit to the end of the map stream |
| Tutor time to first token | 4392 ms | under 2000 ms | 46 | fail | Upper bound: message request to the end of the reply stream |
| Non-LLM API endpoints | 441 ms | under 300 ms | 2121 | fail | Exact: request duration, reads of me, topics and dashboard |

Non-LLM reads, p95 by endpoint: current user (`/v1/me`) 325 ms, topics list (`/v1/topics`) 408 ms,
dashboard (`/v1/dashboard`) 540 ms.

- Run: 2 minutes per scenario, 9 virtual users at once (4 non-LLM reads, 2 cached-map, 1 new-map,
  2 tutor), fixture model replies with 800 ms of latency each.
- Build: the working tree on top of commit `02a95d0`, compose stack with the `fixture` LLM.
- One of the 2,121 non-LLM reads answered 500 during the run; the cause was not captured.

What the numbers mean:

- **Streamed endpoints are upper bounds.** k6's HTTP client reads a streamed body to its end, so
  the first event is never later than the number shown. A pass is real evidence; a fail only says
  the stream did not finish in time.
- **New maps and the tutor are far over target on this machine.** A new topic runs several model
  steps (name, policy check, match) before its map is built, and each one waits the 800 ms of
  latency. The worker then builds the map while the API serves other users. The tutor's reply took
  over 4 s at the 95th percentile, which is more than one model latency. The run did not separate
  those costs, so the next step is to profile a new-map build and a tutor message, not to change
  the targets.
- **Non-LLM reads are slow under this load.** The API's database pool, and the worker and web app
  that share the laptop, compete for the same CPU, so requests queue. The run did not separate
  pool waits from CPU use.
- **Concurrency was kept low on purpose.** An earlier run with 20 virtual users hit the database
  pool timeout on sign-ups, which left every later request without a session (401). Those numbers
  were not valid, so this run has nine users and their sign-ups are staggered.

The hosted instance has not been measured yet. Its results will come from the same job, run
against that host, and this page will be updated with them.

## How it is measured

The scripts are [`infra/k6/run.sh`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/infra/k6/run.sh) (starts the stack and runs k6) and [`infra/k6/scenarios.js`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/infra/k6/scenarios.js) (the scenarios):

- `scenarios.js` runs four scenarios at once: non-LLM reads, a cached map (a topic whose map
  already exists), a new map (a topic nobody has built, so the worker builds it), and the tutor's
  first token. Each virtual user signs up once and keeps its session cookies.
- `report.py` reads the k6 summary, compares the 95th percentile of each target with its target,
  and writes the table above. It exits with 1 when a target is missed or has no samples.
- `compose.load.yml` is a compose overlay. It sets the `fixture` LLM with the latency, and it swaps
  the shipped rate limits for the lenient file the integration tests use, so the test is not cut
  short by per-user limits.
- `run.sh` brings up a fresh stack from the repository (random secrets, a temporary folder), runs
  k6 in the `grafana/k6` container on the stack's network, writes the report to
  `infra/k6/results/`, and tears the stack down.

The fixture LLM answers from recorded replies in [`config/llm-fixtures`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/config/llm-fixtures/README.md),
after `LLM_FIXTURE_LATENCY_MS` (default 0, the load test sets 800). A topic the recordings do not
name gets a sense of its own name, so each new topic is a new map.

The models are not called, so these numbers do not include real model latency. Real model time
would add to the tutor and new-map figures.

## Running it

On a machine with Docker and the compose plugin (Linux, macOS or Windows):

```bash
bash infra/k6/run.sh                                 # 2 minutes per scenario, 800 ms model latency
DURATION=30s LLM_FIXTURE_LATENCY_MS=500 bash infra/k6/run.sh
```

In CI, run the **Load test** workflow by hand (`workflow_dispatch`). It builds the stack, runs the
test, puts the report in the job summary and keeps the files as an artifact. It fails when a
target is missed. Run it before each release tag and keep the report.

The job is not part of the regular pull request checks: it takes several minutes and builds the
images.
