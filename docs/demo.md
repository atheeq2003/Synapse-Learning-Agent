# Live demo

Synapse has a read-only demo account. Anyone can open it without an email address or a password,
see a learner's map, tutor thread and dashboard, and try the parts of the app that read. Nothing you
do in the demo changes the demo account or any other learner's data.

**Public address:** not published yet. When the hosted instance has one, this page gives it. Until then,
run the demo on your own machine as described below.

## What the demo shows

The demo account is seeded with a learner who has studied for a few weeks:

- a map for **Transformers** and a map for **RNN**, with each node's state (unknown, learning, learned
  or fading);
- the **refresh** moment: a prerequisite that has started to fade, which the dashboard names as the
  thing to review before Transformers;
- the **relate** moment: an explanation that builds on a concept the learner already knows
  ("LSTM is the RNN you learned on ..., plus three gates");
- tutor exchanges, and the memory notes and evidence they produced.

The seed is written from [`config/demo-learner.yaml`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/config/demo-learner.yaml). The
evidence in it goes through the same code a learner's answers do, so the states the demo shows come
from the same rules.

## What a visitor can do

- Read the map, the dashboard, the tutor threads, the memory list and the sessions and access log of
  the demo account.
- Ask the ask box a question. Starting an agent run is refused, because the demo account cannot start
  runs.
- See the write controls (new topic, check me, I know this, I don't know this, rating buttons) with
  their tooltips. They are disabled. Some write controls on settings, memory and plans are not disabled
  yet: pressing one gets a refusal from the server (`demo_read_only`), and nothing changes.

A visitor's session lasts two hours. The demo account has a password that nobody keeps, so there is
no way to sign in to it by hand.

## Running it yourself

With the stack running and the demo flag on (`FEATURE_DEMO` in `.env`, described in
[`.env.example`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/.env.example)), and
`MAINT_DATABASE_URL` set, because the seed runs as the maintenance role:

```sh
cd apps/api
uv run --env-file ../../.env synapse seed-demo
```

The command is idempotent: each run clears what the demo account holds and writes the fixture again.
On the hosted instance a daily job does the same at 04:10 UTC, and only while the demo flag is on.
The [self-hosting guide](self-hosting.md) covers the stack itself.
