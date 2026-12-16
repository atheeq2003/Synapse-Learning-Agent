# Hosted deployment

Every green CI run on `main` deploys the hosted instance. The pipeline is
[`.github/workflows/deploy.yml`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/.github/workflows/deploy.yml). This page covers the one-time
setup. Self-hosting with Docker Compose is a separate guide: see [self-hosting](self-hosting.md).

## What runs where

| Part | Host | Notes |
|------|------|-------|
| Web app | Vercel | Built by Vercel from `apps/web`. |
| API | Railway | Built from [`apps/api/Dockerfile`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/apps/api/Dockerfile); the root [`railway.toml`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/railway.toml) sets the `/readyz` health check, so Railway moves traffic only after it passes. |
| Postgres 18 + pgvector | Neon | Create the `vector` extension and the roles with `synapse roles bootstrap` once. |
| Redis | Railway | Add the Redis service to the same project. |

## The pipeline

1. **Migrate.** `alembic upgrade head` runs once, as `synapse_migrate`, before any new code starts.
   Schema changes add first and remove later, so the release still running keeps working.
2. **API.** `railway up` builds and starts the new release. The job then waits until
   `$API_BASE_URL/readyz` reports this commit as its `release`, so the old release answering does
   not count.
3. **Web.** `vercel build` and `vercel deploy --prebuilt --prod`.
4. **Smoke.** `synapse smoke` signs up a throwaway account (a Resend test address), signs in, reads
   `/v1/me` and checks the browser preflight from the web origin. `synapse maint delete-user` then
   removes the account, even when a step failed after the account was picked. Account deletion in the API arrives in a later release;
   until then this command is the only way to remove a user.

Manual runs are accepted only from `main`. The deploy jobs run only when the repository variable
`DEPLOY_ENABLED` is `true`. Until then the workflow ends as skipped and `main` stays green. CI also builds the API image and fails on a critical
vulnerability that has a fix (Trivy, `image-scan`).

## One-time setup

1. **Domain.** Put the web app and the API on one parent domain, for example `app.example.com` and
   `api.example.com`, both over HTTPS.
2. **Neon.** Create a Postgres 18 project. Run `synapse roles bootstrap` once from your machine with
   `ADMIN_DATABASE_URL`, `DATABASE_URL` and `MIGRATE_DATABASE_URL` set (see
   [`.env.example`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/.env.example)), then remove the admin URL.
3. **Railway.** Create a project with the API service (connected to this repository, or deployed only
   by the workflow) and a Redis service. Set these on the API service:

   | Variable | Value |
   |----------|-------|
   | `INSTANCE_MODE` | `hosted` |
   | `DATABASE_URL` | the `synapse_app` URL |
   | `REDIS_URL` | the Railway Redis URL |
   | `USER_REF_SECRET` | a random string of 32 characters or more |
   | `WEB_BASE_URL` | `https://app.example.com` (the one origin CORS allows, with credentials) |
   | `API_BASE_URL` | `https://api.example.com` |
   | `COOKIE_DOMAIN` | `example.com`, so the session cookie works on both subdomains |
   | `TRUSTED_PROXY_HOPS` | `1` |
   | `RELEASE` | `${{RAILWAY_GIT_COMMIT_SHA}}` (the deploy waits for `/readyz` to report the commit it deployed) |

   Hosted mode turns email on, so also set `RESEND_API_KEY` and `EMAIL_FROM`, or set
   `FEATURE_EMAIL=false` until email is ready. Add `SENTRY_DSN` and the OAuth client ids and secrets
   when you have them.
4. **Vercel.** Create a project with root directory `apps/web` and "Include files outside the root
   directory" on. Set `NEXT_PUBLIC_API_BASE_URL` to the API address, and the Sentry variables if used.
5. **GitHub.** In the repository settings add an environment named `production`, then:

   | Kind | Name | Value |
   |------|------|-------|
   | Secret | `MIGRATE_DATABASE_URL` | the `synapse_migrate` URL |
   | Secret | `RAILWAY_TOKEN` | a Railway project token |
   | Secret | `VERCEL_TOKEN`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID` | from Vercel |
   | Variable | `API_BASE_URL` | `https://api.example.com` |
   | Variable | `WEB_BASE_URL` | `https://app.example.com` |
   | Variable | `RAILWAY_SERVICE` | the API service name (default `api`) |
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
- **API never passes `/readyz`.** Railway keeps the old release serving. The log names the failing
  check (`postgres`, `redis` or `schema`).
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
