# Hosted deployment

The hosted instance is one machine (an AWS EC2 instance) running the same Docker Compose stack
that [self-hosting](self-hosting.md) describes: Caddy in front, then the web app, the API, the
workers, Postgres 18 with pgvector and Redis. Every green CI run on `main` deploys it. The pipeline
is
[`.github/workflows/deploy.yml`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/.github/workflows/deploy.yml).
This page covers the one-time setup.

## What runs where

| Part | Where | Notes |
|------|-------|-------|
| Caddy | the machine | One origin: the web app at `/`, the API at `/api`. Gets and renews the certificate. |
| Web app, API, workers, Beat | the machine | Built from this checkout by `docker compose up --build`. |
| Postgres 18 + pgvector, Redis | the machine | Docker volumes. Not reachable from outside the machine. |
| Backups | the machine, then S3 | `infra/compose/backup.sh`, nightly; copied to an S3 bucket (see below). |

## The pipeline

1. **Back up, then build and start.** The job connects over SSH, checks out the commit CI just
   passed, takes a backup, sets `RELEASE` to the commit and runs
   `docker compose up --build -d --wait`. The `migrate` service upgrades the schema before the new
   API starts. Schema changes add first and remove later, so the release still running keeps working.
2. **Wait for the release.** The job waits until `$API_BASE_URL/readyz` reports this commit as its
   `release`, so the old release answering does not count.
3. **Seed the demo.** `synapse seed-demo` rebuilds the demo account from the committed fixture.
4. **Smoke.** `synapse smoke` signs up a throwaway account (a Resend test address), signs in, reads
   `/v1/me` and checks the browser preflight from the web origin. `synapse maint delete-user` then
   removes the account on the machine, even when a step failed after the account was picked.

Manual runs are accepted only from `main`. The deploy jobs run only when the repository variable
`DEPLOY_ENABLED` is `true`. Until then the workflow ends as skipped and `main` stays green. CI also
builds the API image and fails on a critical vulnerability that has a fix (Trivy, `image-scan`).

## One-time setup

1. **AWS.** Create the instance (Ubuntu LTS, a type from the free-plan list; add 2 GB of swap if the
   machine has 2 GB of memory), a security group that allows ports 22 (your address only), 80 and
   443, an S3 bucket for backups (private, with a lifecycle rule that deletes objects after 30 days
   or less), and an AWS budget alert. Turn on automatic security updates
   (`unattended-upgrades`) and patch the machine by hand once a month.
2. **Domain.** Point an A record for the site name (for example `learn.example.com`) at the
   instance's address. Caddy gets the certificate on the first start.
3. **Docker and the checkout.** Install Docker Engine with the Compose plugin. Create a `deploy`
   user in the `docker` group, clone the repository to `/opt/synapse`, and create `/srv/synapse-backups`
   owned by that user.
4. **`.env`.** Copy `.env.example` to `/opt/synapse/.env` and fill it in as for self-hosting, with
   these hosted values:

   | Variable | Value |
   |----------|-------|
   | `INSTANCE_MODE` | `hosted` |
   | `WEB_BASE_URL`, `SITE_ADDRESS` | `https://learn.example.com` |
   | `ANTHROPIC_API_KEY` | the provider key |
   | `RESEND_API_KEY`, `EMAIL_FROM` | for email (hosted mode turns email on); or `FEATURE_EMAIL=false` until it is ready |
   | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | the Langfuse project keys, if you use one |
   | `SENTRY_DSN` and the OTLP settings | if you use them |

   `API_BASE_URL` and `TRUSTED_PROXY_HOPS` are set by the compose file (Caddy is the one proxy, the
   API sits under `/api` on the same origin), so leave them out. Keep `.env` out of version control.
5. **Backups.** Add the nightly line from [self-hosting](self-hosting.md) to the deploy user's crontab,
   and copy the files to the bucket after each run (for example `aws s3 sync /srv/synapse-backups
   s3://BUCKET/ --sse`). Do a restore drill on a second machine before launch.
6. **GitHub.** In the repository settings add an environment named `production`, then:

   | Kind | Name | Value |
   |------|------|-------|
   | Secret | `DEPLOY_SSH_KEY` | the private key of the `deploy` user (a key made only for this) |
   | Secret | `DEPLOY_KNOWN_HOSTS` | the machine's host key line (`ssh-keyscan -t ed25519 HOST`, checked by hand) |
   | Variable | `DEPLOY_HOST` | the machine's address |
   | Variable | `DEPLOY_USER`, `DEPLOY_PATH` | `deploy` and `/opt/synapse` (these are the defaults) |
   | Variable | `API_BASE_URL` | `https://learn.example.com/api` |
   | Variable | `WEB_BASE_URL` | `https://learn.example.com` |
   | Variable | `DEPLOY_ENABLED` | `true`, once everything above exists |

## Upgrading to mastery scores (v0.3)

Evidence recorded before v0.3 has to be replayed once under the mastery rules. After the new
release is live (its migrations applied), run `synapse rescore` with `MAINT_DATABASE_URL` set. It
keeps every event and rebuilds each learner's scores and states from them. A concept that comes
out Learned gets its first review a few days after the run, however old the evidence is. If the
run fails, fix the cause and run the same command again.

Some concepts that earlier releases showed as known are not Learned under the new rules, and go
back on the learning path. The command prints how many (it is also stored in
`rescores.known_not_learned`). Put that number in the v0.3 release notes.

## Upgrading to review scheduling

The release that schedules reviews queues the rescore again (its migration does). After that
release is live, run `synapse rescore` with `MAINT_DATABASE_URL` set, once more. It stores each
Learned concept's review card and folds every review into the cards. The command is safe to run
again, as above.

## Operator commands and the audit log

Every operator action is a `synapse` command, and each one writes one entry to the audit log with
the operator as the actor (no user). There is no admin page or admin API. The commands that
change shared or instance state run in the maintenance role's transaction (`MAINT_DATABASE_URL`):

- `synapse basemap rebuild --topic ID` drops a topic's cached base map. The next request for the
  topic builds it again, under that learner's budget. A concept that still has evidence, a thread
  or another reference is kept. A map that a learner has extended is refused, and nothing changes.
- `synapse concepts merge OLD_ID NEW_ID` makes the old concept an alias of the new one, moves its
  edges (dropping any that would close a loop) and rescores the learners it touches. Learners keep
  their evidence and threads; the old id resolves to the new one.
- `synapse embeddings reembed` embeds every concept again with the configured model and records
  the model. Run it after changing the embedding model.
- `synapse rescore`, `synapse breaker set-limit`, `synapse questions retract` and
  `synapse roles bootstrap` also write their entries. The first bootstrap runs before the first migration, when there is no audit table yet, so it writes none.

Audit entries older than one year are deleted by a nightly job, the only deletion path for them.

## When a deploy fails

- **Migration fails.** Nothing else has run. Fix forward with a new migration.
- **API never passes `/readyz`.** `up --wait` fails and the job stops. `docker compose logs api` on the
  machine names the failing check (`postgres`, `redis` or `schema`). The job took a backup first, so
  you can restore it (see [self-hosting](self-hosting.md)) or fix forward.
- **Smoke fails.** The new release is already live. The job log names the step and the HTTP status,
  never the account or a response body.

## Releases

A `vMAJOR.MINOR.PATCH` tag runs the release workflow (`.github/workflows/release.yml`). It:

- builds `ghcr.io/<owner>/synapse-api:<version>` and `ghcr.io/<owner>/synapse-web:<version>` and
  pushes them, after Trivy finds no critical vulnerability with a fix in either image;
- waits for CodeQL to analyse the tagged commit in every language, and stops on an open critical
  CodeQL alert on the tag;
- writes the changelog from the Conventional Commits since the previous release, the offline eval
  report, and one CycloneDX SBOM per image;
- attaches those four files to the GitHub release. It stops before the release is created when one
  of them is missing. A malformed file is found only at that last check, which runs after the
  images are pushed, so a malformed file leaves the images in the registry but no GitHub release.

The web image's API address is fixed when the image is built: set the repository variable
`RELEASE_API_BASE_URL` to the hosted API's public address before tagging. A published release
refuses to build the web image without it. A self-hosted stack builds its web image from source
with its own address (`infra/compose`).

To rehearse on a tag, run the workflow by hand on that tag. `dry_run` is on by default: the images
are built and scanned, and the four assets are checked and kept as the `release-rehearsal` workflow
artifact. Nothing is pushed and no release is made.
