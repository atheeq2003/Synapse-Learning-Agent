# Privacy

This page says what Synapse stores, where, for how long, and which model provider receives which
text. It describes the code in this repository. Where a value depends on how an instance is run
(the hosted instance or a self-hosted one), the difference is named.

## The short version

- Your learning memory is never used to train a model, and it is never shared with another
  learner. It is yours: you can export it, reset it, or delete it with your account.
- Your text goes to the model provider that answers your requests. It goes to Langfuse (model traces)
  and to the email provider only where those are turned on. Nothing else receives it.
- Logs, metrics, traces and error reports hold no personal data and no message text. Message text
  lives in the database, and outside it only in three short-lived places: the agent request waiting for
  a worker and the live event streams in Redis, and the model debug text in Langfuse. Each is described
  below.

## What is stored

Everything below is user-owned. Each table has a `user_id` (or `owner_user_id`), row-level security
that limits each database session to its own user's rows, and an entry in the account registry that
deletion and export both read. Deleting an account or resetting memory removes the rows listed here.

| Data | What it is | Removed by |
|---|---|---|
| Account | Your email address, a password hash (or the sign-in provider link), your settings | Deleting your account |
| Sessions | A digest of each session token (never the token), the user agent (up to 256 characters) and a two-letter country code from your proxy's header when one is set | Sign-out, a password reset, 30 days without use (the session ends), or deleting your account |
| Sign-in and access log | The time and result of each sign-in, and the export downloads; IP addresses only as keyed hashes | Entries are kept for the audit retention below; deletion replaces identifying parts with an anonymous marker |
| Topics and maps | The topics you typed and your personal map of each | Deleting your account |
| Evidence and knowledge state | Each answer you gave to a check, the grades, and what they say about what you know | Deleting your account, or resetting memory |
| Tutor threads and messages | Your messages and the replies they received | Deleting your account, or resetting memory |
| Learning memory notes | Short notes about what you have learned and where you got stuck, extracted from your conversations | Deleting your account, or resetting memory |
| Study plans and relate plans | Plans made by the planner agent, and the explanations that relate a new concept to one you know | Resetting memory, or deleting your account |
| Agent runs | The status, route and stop reason of each run, and a digest of each step's inputs and outputs; the request text is not kept in the run row | Deleting your account |
| Your model key (self-hosted: not used) | On the hosted instance only, a key you supply for your own calls, encrypted with AES-256-GCM | Removing the key, or deleting your account |
| Memory exports | A JSON archive of your memory, written when you ask for one | Expires 24 hours after it is ready |

Shared content is not yours: concept names, the concept graph and the base maps are shared by all
learners. They hold no personal data. Questions the model writes for the shared bank are shared
too, and a question you answer is recorded as evidence for you only.

## Where it is stored

- **Hosted instance:** one machine (AWS EC2) runs the whole stack. Postgres 18 with pgvector holds
  the rows above, on that machine's disk. Redis holds short-lived state only (rate-limit counters,
  the demo visitor sessions, live streams and the text of an agent request waiting for a worker).
  The web app keeps no learner data of its own. Nightly backups of the database are copied to a
  private S3 bucket and deleted after 30 days or less. Exports go to local disk or to an
  S3-compatible bucket, as configured.
- **Self-hosted instance:** the operator's machine. The data never leaves it, except for the calls
  to the model provider the operator configures and the outside services the operator turns on.
- Embeddings (the model that compares concept names) run inside the API and worker images. Your text
  is not sent to an embedding service.

## How long it is kept

| Item | Retention |
|---|---|
| Learning memory and account | Until you reset memory or delete the account. Account deletion runs as a background job that retries until it finishes, waiting up to one hour between tries. |
| Sessions | Until you sign out, your password changes, or the session is unused for 30 days |
| Audit and sign-in log | 365 days, then a nightly job removes it |
| Exports | 24 hours after the archive is ready; the download link itself is valid for 5 minutes |
| Build and agent-run event streams | Kept in Redis for an hour after the map build or agent run ends, then gone |
| Agent request text waiting for a worker | Kept in Redis until a worker takes it, and 15 minutes at most; a request no worker takes is dropped |
| Model debug text (prompts and replies in traces) | Hosted: 30 days, then a nightly job deletes it. Self-hosted: metadata only, unless the operator sets `LLM_TRACE_CONTENT=true` |
| Demo visitor session | 2 hours, then it expires |
| Backups | 30 days or less, set by the operator. A restore deletes again the accounts deleted since the backup was taken. |

Deleting an account also deletes its model debug traces and confirms the deletion. A trace that the
observability service ingests after that confirmation is the one residual gap: see the
[security review](security-review.md), finding 7.

## Who receives which text

| Recipient | Receives | When |
|---|---|---|
| **Model provider** (the hosted instance uses Anthropic's API; a self-hosted instance uses the provider its operator configures) | The text a feature needs to answer you: the topic you type, the answers you give to checks, your tutor messages, with the concept and the memory notes the model is given with them, the request you send to an agent and what its read-only tools return | Each time a feature calls the model |
| Model provider, for shared content | Topic names and concept names only, using the instance's own key. Your memory is not part of these calls. | When a base map or a question is built for the shared graph |
| **Langfuse** (model observability; off unless configured) | Hosted: prompt and reply text for 30 days, tagged with a keyed hash of your user id. Self-hosted: metadata only (model, tokens, cost, prompt version) unless `LLM_TRACE_CONTENT=true` | Only where it is configured |
| **Hosting provider** (hosted instance: AWS, one EC2 machine and an S3 bucket) | The machine: everything the stack stores and serves. S3: the nightly database backups, for 30 days or less | Always, on the hosted instance |
| **Sentry** (error reports; off unless configured) | Errors with their release and trace id. No request bodies, cookies, headers or user data | Only where it is configured |
| **Email provider** (off unless configured) | Your address and the content of the message (a confirmation or reset link, a review reminder) | Only when email is on |
| **S3-compatible storage** (only when configured for exports) | Export archives, until they expire | When you ask for an export |

Nothing else receives your text. Logs and metrics never contain your email address, your messages,
or your user id; the id that appears in logs is a keyed hash (`user_ref`).

The only model provider in this version is Anthropic's API, configured in `config/llm.yaml`. Each
provider has its own terms for the text it receives; Synapse does not control those terms. The
hosted instance does not use your learning memory to train any model, and no other learner ever
sees it.

## Your choices

- **See it:** the memory page lists what Synapse holds, and the export gives you all of it as one file
  ([export format](export-schema.md)).
- **Correct it:** correct a memory note, reset memory (keeps the account), or delete the account.
- **Remove a model key:** a key you supplied (hosted instance only) can be removed at any time.
- **Self-host it:** the [self-hosting guide](self-hosting.md) runs the whole stack on your own machine,
  with no outside services unless you turn them on.
