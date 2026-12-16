# API reference

This page is generated from the OpenAPI document the API serves
([`packages/api-client/openapi.json`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/packages/api-client/openapi.json)).
Do not edit it by hand: run `uv run --no-project python tools/docs/openapi_reference.py` after a
route or schema change. CI fails when it is out of date.

Every route is under `/v1`. Errors are `application/problem+json` (RFC 9457) with a stable `code`.
Routes that change data carry the `X-Synapse-CSRF` header and need the session cookie; the
`effects` column says what a route does: `read`, `write` (changes data) or `llm` (calls a model).

## Routes

### `GET /v1/agent/allowance`

Get Allowance

Whether the learner can start agent runs here, and how many they have left today. The ask
box reads it; a demo account or an instance with agents off is `available: false`.

Operation `get_allowance`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | Allowance | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/agent/runs`

Post Run

Start an agent run. It is charged to the learner's budget (its worst case is held, never
more than what is left). 403 `demo_refused` for the demo account; 402 `budget_exceeded` when
the month's budget is used up; 503 `breaker_open` when the instance's daily limit is reached;
429 `agent_daily_limit` with the time it resets; 404 `not_found` when agents are off here.

Operation `post_run`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: RunRequest.

| Status | Body | Meaning |
|---|---|---|
| 202 | RunStarted | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/agent/runs/{run_id}`

Get Run

A run's status, route, stop reason and the plan it stored, for a page that opens after the
run started. 404 `not_found` for a run that is not yours.

Operation `get_run`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `run_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | RunState | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/agent/runs/{run_id}/cancel`

Cancel Run

Stop a run. A queued run ends now; a running one stops at its next step as `done` and
cancelled. What it spent is kept and the rest of its hold is released. 404 `not_found` for a
run that is not yours.

Operation `cancel_run`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `run_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | RunState | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/agent/runs/{run_id}/stream`

Get Run Stream

Stream a run's steps, tool calls, answer and stop. Reconnect with `Last-Event-ID` to get
only what came after it. After the stream has expired (an hour after the run ended) the
stream is a snapshot from the run's row. 404 `not_found` for a run that is not yours.

Operation `get_run_stream`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `run_id` | path | yes | string |  |
| `Last-Event-ID` | header | no | string or null | Entry id to resume after. |

| Status | Body | Meaning |
|---|---|---|
| 200 | AgentEvent | `text/event-stream`. Each event has `event: <type>`, a JSON `data:` line shaped like `AgentEvent`, and, when it came from the run's stream, an `id:` to resume from with `Last-Event-ID`. Lines starting with `:` are pings. |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/answers/{answer_id}`

Get Answer

The state of one of your answers. 404 for an id that is not yours.

Operation `get_answer`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `answer_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | AnswerResult | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/audit/events`

List Events

The caller's security events, newest first. Empty is a valid answer; another user's
events are never listed, whatever cursor is sent.

Operation `list_events`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `cursor` | query | no | string or null |  |
| `limit` | query | no | integer |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | EventList | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/confirm-email`

Confirm Email

Confirm the address with the token from the emailed link.

429 `rate_limited` above the per-IP limit.

Operation `confirm_email`. Effects: write.

Request body: ConfirmEmail.

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/confirm-email/resend`

Resend Confirmation

Email a new confirmation link, if the address has an unconfirmed account.

429 `rate_limited` above the per-IP or per-address limit.

Operation `resend_confirmation`. Effects: write.

Request body: EmailAddress.

| Status | Body | Meaning |
|---|---|---|
| 202 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/demo`

Start Demo

Open the demo account as a visitor, with no form: sets the cookies, and the visitor can
only read. The session lasts two hours, is kept in Redis and is never listed or audited.
404 when this instance has no demo; 503 `demo_unavailable` until the demo account is seeded.

Operation `start_demo`. Effects: write.

| Status | Body | Meaning |
|---|---|---|
| 200 | Me | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/auth/oauth/{provider}/callback`

Oauth Callback

Finish the flow the provider sent the browser back from.

A refused flow sends the browser to the web app's `/sign-in?error=<code>`, where the code is
`oauth_failed` (not a clean, fresh, matching answer), `oauth_email_in_use` (the address has an
account that has not linked this provider), `oauth_account_in_use`, or `account_deleting` (the
account is being deleted; nothing is created). An instance with no web app answers the same
refusals as problems: 400, 409, 409 and 409. 429 `rate_limited` above the per-IP limit.

Operation `oauth_callback`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `provider` | path | yes | string |  |
| `code` | query | no | string or null |  |
| `state` | query | no | string or null |  |
| `error` | query | no | string or null |  |

| Status | Body | Meaning |
|---|---|---|
| 303 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/auth/oauth/{provider}/start`

Oauth Start

Send the browser to the provider. With a working session, the flow links the provider to
that account.

429 `rate_limited` above the per-IP limit.

Operation `oauth_start`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `provider` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 302 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/password-reset`

Request Password Reset

Email a password reset link, if the address has an account.

429 `rate_limited` above the per-IP or per-address limit.

Operation `request_password_reset`. Effects: write.

Request body: EmailAddress.

| Status | Body | Meaning |
|---|---|---|
| 202 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/password-reset/confirm`

Reset Password

Set a new password with the token from the emailed link.

429 `rate_limited` above the per-IP limit.

Operation `reset_password`. Effects: write.

Request body: PasswordResetConfirm.

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/sign-in`

Sign In

Start a session: sets the `synapse_session` and `synapse_csrf` cookies.

401 `invalid_credentials` for an unknown address or a wrong password alike; 429
`rate_limited` above the per-IP or per-address limit. A wrong password or unknown address is
audited as a failed sign-in; a 429 writes no row.

Operation `sign_in`. Effects: write.

Request body: SignIn.

| Status | Body | Meaning |
|---|---|---|
| 200 | Me | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/sign-out`

Sign Out

End this session and clear its cookies. Needs the `X-Synapse-CSRF` header. A visitor of
the demo account ends its Redis session; nothing is written.

Operation `sign_out`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/auth/sign-up`

Sign Up

Create an account. A confirmation link is emailed when the instance sends email.

429 `rate_limited` above the per-IP limit.

Operation `sign_up`. Effects: write.

Request body: SignUp.

| Status | Body | Meaning |
|---|---|---|
| 202 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/concepts/{concept_id}/dont-know`

Post Dont Know

"I don't know this": the concept is Unknown again at once and goes back on the path; any
verification of it ends. 403 `email_not_confirmed`, 404 for a concept that does not exist.

Operation `post_dont_know`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: SelfReportRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | DontKnowOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/concepts/{concept_id}/explain-back`

Post Explain Back

Grade an explanation of a concept. 403 `email_not_confirmed`, 404 for a concept that does not
exist, 422 `invalid_answer` for an empty or one-word explanation (no model call), 409
`explain_back_unavailable` when the concept has no key points yet, 503 `grader_unavailable`
when grading cannot run (nothing is recorded).

Operation `post_explain_back`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: ExplainBackRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | ExplainBackOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/concepts/{concept_id}/know`

Post Know

"I know this": record the self-report and start a verification. The state does not change
until the answers are graded. 403 `email_not_confirmed`, 404 for a concept that does not
exist.

Operation `post_know`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: SelfReportRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | VerificationOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/concepts/{concept_id}/quick-check`

Post Quick Check

Start a quick check on a concept. 403 `email_not_confirmed`, 404 for a concept that does
not exist.

Operation `post_quick_check`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: QuickCheckStart.

| Status | Body | Meaning |
|---|---|---|
| 200 | QuickCheckOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/concepts/{concept_id}/refresh-offer`

Get Refresh Offer

The weak prerequisite to offer before this concept: a direct prerequisite that the learner
Learned and that is now Fading or below the mastery threshold, and that has a review due now.
Null when there is none. Nothing is written. 404 when the concept is not there.

Operation `get_refresh_offer`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | RefreshOfferOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/concepts/{concept_id}/refresh-review`

Get Refresh Review

The one review of this prerequisite for a refresh, with its question. Answer it through
`POST /v1/reviews/{concept_id}/questions/{question_id}/answer`, which records the evidence on
this concept. Null when the review is not due or cannot be served. 404 when the concept is not
there.

Operation `get_refresh_review`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | RefreshReviewOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/concepts/{concept_id}/score`

Get Concept Score

Why the signed-in learner's score on a concept is what it is: every piece of their
evidence that changed it. 404 when they have no score on it.

Operation `get_concept_score`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ScoreExplanation | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/concepts/{concept_id}/thread`

Get Concept Thread

The learner's thread on this concept, if it has one, with its messages. Nothing is
created: 404 when there is none yet (open it with the POST, which a visitor cannot use).

Operation `get_concept_thread`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ThreadOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/concepts/{concept_id}/thread`

Open Thread

The learner's thread on this concept: the same one every time, created on first use, with
its messages. Opening it also queues the concept's relate plan when the learner has enough
Learned concepts; the plan is computed in the background. 404 for a concept that does not
exist.

Operation `open_thread`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | ThreadOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/dashboard`

Get Dashboard

The signed-in learner's home page: at most 10 next steps (the review card first when
reviews are due, then the next concept on each active topic, newest topic first), the topics
with their state counts, the graph of every concept they hold, and the answers still waiting
for a grade. States and scores are computed by the server from the learner's evidence.

Operation `get_dashboard`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | DashboardOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/exports`

Request Export

Start an archive of everything the learner's memory holds: knowledge states, notes, the
evidence log, tutor threads and misconception flags. If one is already being prepared, that
one is returned. Poll `GET /v1/exports/{id}` until it is `ready`, then open its download.
Needs the `X-Synapse-CSRF` header.

Operation `request_export`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 202 | ExportStatus | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/exports/{export_id}`

Get Export

The status of one of the learner's archives. 404 when it is not theirs.

Operation `get_export`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `export_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ExportStatus | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/exports/{export_id}/download`

Download Export

Audit the download and redirect to a link to the JSON archive, valid for five minutes.
409 `export_not_ready` while it is being prepared or has failed; 410 `export_expired` after
24 hours. 404 when it is not the learner's.

Operation `download_export`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `export_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 302 | none | Redirect to the archive, valid for five minutes |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/instance`

Get Instance

Operation `get_instance`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | Instance | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/llm-keys`

List Keys

The learner's saved keys: metadata only.

Operation `list_keys`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | list of KeyOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `PUT /v1/llm-keys/{provider}`

Save Key

Save the learner's key for `provider`, replacing an earlier one. The response never holds
the key. Needs the `X-Synapse-CSRF` header.

Operation `save_key`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `provider` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: KeySave.

| Status | Body | Meaning |
|---|---|---|
| 200 | KeyOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/llm-keys/{provider}`

Delete Key

Delete the learner's key for `provider`. 404 when there is none. Needs the CSRF header.

Operation `delete_key`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `provider` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/me`

Get Me

The account of the session's user. 401 `not_authenticated` without a working session.

Operation `get_me`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | Me | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/me/deletion`

Request Deletion

Delete the signed-in account and everything in it.

The account becomes `deleting`, every session ends (the cookies are cleared) and a background
job removes the data, within 24 hours. 422 `deletion_not_confirmed` unless `confirm` is
`delete`. Needs the `X-Synapse-CSRF` header.

Operation `request_deletion`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: DeletionRequest.

| Status | Body | Meaning |
|---|---|---|
| 202 | DeletionRequested | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/memory`

Get Memory

The concepts the signed-in learner has evidence or memory notes on, newest activity first,
each with the topics whose map holds it, its state and its number of notes. `q` filters by
name (case-insensitive). Pass `next_cursor` as `cursor` for the next page; 422
`invalid_cursor` for a cursor this route did not make.

Operation `get_memory`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `q` | query | no | string or null |  |
| `cursor` | query | no | string or null |  |
| `limit` | query | no | integer |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | MemoryList | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/memory/concepts/{concept_id}/notes`

Get Memory Notes

The signed-in learner's memory notes on one concept, newest first (at most 50). Deleted
notes are never listed; a concept with no notes of theirs gives an empty list.

Operation `get_memory_notes`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | MemoryNotes | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/memory/concepts/{concept_id}/notes`

Delete Memory Notes

Delete every memory note of the signed-in learner on one concept, as one edit (written to
their access log). Returns how many were deleted (0 when there were none, and then nothing
is written). Needs the `X-Synapse-CSRF` header.

Operation `delete_memory_notes`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | NotesDeleted | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/memory/notes/{note_id}`

Delete Memory Note

Delete one of the signed-in learner's memory notes: the tutor no longer uses it and the
evidence log records the edit. Deleting it again changes nothing. 404 when it is not theirs.
Needs the `X-Synapse-CSRF` header.

Operation `delete_memory_note`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `note_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/memory/reset`

Request Reset

Delete the learner's learning memory and keep the account: every concept state, the
evidence behind them, misconception flags, memory notes and tutor threads. Sign-in, sessions,
settings and topics stay. If a reset is already running, that one is returned. Poll
`GET /v1/memory/reset/{id}` until it is `done`. 422 `deletion_not_confirmed` unless `confirm`
is `delete`. Needs the `X-Synapse-CSRF` header.

Operation `request_reset`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: ResetRequest.

| Status | Body | Meaning |
|---|---|---|
| 202 | ResetStatus | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/memory/reset/{reset_id}`

Get Reset

The status of one of the learner's memory resets. 404 when it is not theirs.

Operation `get_reset`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `reset_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ResetStatus | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/messages/{message_id}/rating`

Rate Message

Say whether a tutor reply, or one analogy in it, helped. An analogy rated not helpful is
left out of the tutor's later prompts for you. 404 for a message that is not your tutor
reply; 409 `message_not_finished` while it still streams or if it failed; 422
`unknown_block` for an analogy id the message does not hold.

Operation `rate_message`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `message_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: RatingRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | RatingOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/messages/{message_id}/relate-feedback`

Rate Relate

Call a reply's relate callout not helpful: that familiar concept is not used again for this
concept. 404 for a message that is not your tutor reply or has no callout; 409
`message_not_finished` while it still streams or if it failed.

Operation `rate_relate`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `message_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: RelateFeedbackRequest.

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/plans/current`

Get Current Plan

The learner's latest accepted plan, with its next day (today, or the first day after it).
Null when no plan has been accepted.

Operation `get_current_plan`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | CurrentPlanResponse or null | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/plans/{plan_id}`

Get Plan

One of the learner's study plans. 404 `not_found` for a plan that is not theirs.

Operation `get_plan`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `plan_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | PlanResponse | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/plans/{plan_id}/accept`

Accept Plan

Accept a proposed plan. It changes only the plan's status; no concept state or review date
changes. Accepting a plan again returns it as it is. 404 `not_found` for a plan that is not
theirs.

Operation `accept_plan`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `plan_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | PlanResponse | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/plans/{plan_id}/discard`

Discard Plan

Discard a proposed plan. It is kept but never offered again; an accepted plan is returned
as it is. No concept state or review date changes. 404 `not_found` for a plan that is not
theirs.

Operation `discard_plan`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `plan_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | PlanResponse | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/probes/{probe_id}`

Get Probe

The probe now. 404 for an id that is not yours.

Operation `get_probe`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `probe_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ProbeOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/probes/{probe_id}`

Delete Probe

"Skip check": the probe ends and what was recorded stays. Safe to repeat. 404 for an id
that is not yours.

Operation `delete_probe`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `probe_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | ProbeOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/questions/{question_id}/answers`

Post Answer

Answer a checked question. 403 `email_not_confirmed`, 404 for a question that is not
served to you (or a `probe_id` that is not yours), 422 `invalid_answer` when the answer does
not fit the question.

Operation `post_answer`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `question_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: AnswerRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | AnswerResult | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/quick-checks/{check_id}`

Get Quick Check

The check now. A `preparing` one looks for questions again. 404 for an id that is not
yours.

Operation `get_quick_check`. Effects: read, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `check_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | QuickCheckOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/quick-checks/{check_id}`

Delete Quick Check

"Skip check": end the check. Answers already graded stay; nothing else changes. Safe to
repeat. 404 for an id that is not yours.

Operation `delete_quick_check`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `check_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | QuickCheckOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/quick-checks/{check_id}/questions/{question_id}/answer`

Post Quick Check Answer

Answer one question of the check. A repeated answer returns the first result. 403
`email_not_confirmed`, 404 for a check or question that is not yours, 409 `quick_check_closed`
once the check has ended, 422 `invalid_answer` for an option that does not exist.

Operation `post_quick_check_answer`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `check_id` | path | yes | string |  |
| `question_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: QuickCheckAnswer.

| Status | Body | Meaning |
|---|---|---|
| 200 | QuickCheckAnswerOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/reminders`

Get Reminders

The learner's reminder settings. Nothing is written.

Operation `get_reminders`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | RemindersOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `PATCH /v1/reminders`

Patch Reminders

Save the fields sent. 422 `reminder_settings_invalid` for a zone the runtime does not know.
Needs the `X-Synapse-CSRF` header.

Operation `patch_reminders`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: RemindersPatch.

| Status | Body | Meaning |
|---|---|---|
| 200 | RemindersOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/reminders/unsubscribe`

Unsubscribe

Turn reminders off for the learner the signed token names. No sign-in and no CSRF header:
the token is the proof. 400 `reminder_link_invalid` for a token this instance did not make.

Operation `unsubscribe`. Effects: write.

Request body: UnsubscribeRequest.

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/reviews`

Get Session

The review session now: the most overdue due reviews, each with one checked question.
Nothing is written and no model is called.

Operation `get_session`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | ReviewSessionOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/reviews/summary`

Get Summary

How many reviews are due now and when the next one falls due.

Operation `get_summary`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | ReviewSummaryOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/reviews/{concept_id}/questions/{question_id}/answer`

Post Review Answer

Grade one review of a concept that is due now. A repeated `idempotency_key` returns the
first result. 403 `email_not_confirmed`; 404 for a concept or question that is not yours to
review; 409 `review_not_due` when the concept is not due; 503 `grader_unavailable` for a
free-text answer when no model is configured.

Operation `post_review_answer`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `concept_id` | path | yes | string |  |
| `question_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: ReviewAnswerRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | ReviewAnswerOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/sessions`

List Sessions

The caller's working sessions, newest first. Revoked and idle ones are not listed.

Operation `list_sessions`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `cursor` | query | no | string or null |  |
| `limit` | query | no | integer |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | SessionList | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/sessions/{session_id}`

Revoke Session

Sign out another device: its next call gets 401 `not_authenticated`.

404 `not_found` for an id that is not one of the caller's working sessions (another user's
included); 409 `session_is_current` for the session making the call: sign out instead.

Operation `revoke_session`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `session_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 204 | none | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/status`

Get Status

No sign-in needed and no user data: the same answer for everyone, so it may be cached
briefly by the browser.

Operation `get_status`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | Status | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/streak`

Get Streak

Operation `get_streak`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `tz` | query | no | string or null | The browser's IANA zone; the saved zone when absent. |

| Status | Body | Meaning |
|---|---|---|
| 200 | StreakOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/threads/{thread_id}`

Get Thread

The thread and its messages. 404 for an id that is not yours.

Operation `get_thread`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `thread_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ThreadOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/threads/{thread_id}/messages`

Post Message

Send a message and stream the tutor's reply.

To retry a reply that ended in `msg.error` (or was failed by the sweeper), send
`retry_message_id`: the same assistant message id is used again and its text starts over.
403 `email_not_confirmed`; 404 for a thread that is not yours; 409 `stream_in_progress` while
the last reply is still streaming, or `retry_not_possible`; 402 `budget_exceeded` or 503
`breaker_open` before any model call (the message is kept, the reply is marked failed).

Operation `post_message`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `thread_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: SendMessageRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | TutorStreamEvent | `text/event-stream`: `msg.start`, then `msg.delta` events, then `msg.done` or `msg.error`. Each has `event: <type>` and a JSON `data:` line shaped like `TutorStreamEvent`. Wait for `msg.done` or `msg.error` before sending again. |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/topics`

Get Topics

The topics the signed-in learner started, newest first (at most 100), each with its
concepts counted by state. States and counts are computed by the server from the learner's
evidence; the same concept has the same state on every topic that holds it.

Operation `get_topics`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | TopicList | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/topics`

Post Topic

Resolve a typed topic to a canonical concept, or list 2 to 4 meanings to choose from.

A resolved topic without a map also starts its build (`map_status`). 422 `topic_refused`
when the content policy says no (nothing is stored); 403 `email_not_confirmed`; 503
`topic_unavailable` when the check cannot run; 429 `map_allowance_exceeded` and 503
`breaker_open` when no new map may start (the topic is not stored).

Operation `post_topic`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: TopicRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | TopicResolved | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `PUT /v1/topics/{topic_id}/calibration`

Put Topic Calibration

Save the answers to the calibration questions, or skip with no answers. The server turns
them into the depth to show (the default depth on skip); the base map never changes. Saving
again replaces the earlier answers. 404 for a topic that is not yours, 409
`topic_not_resolved` while it waits for a meaning, 422 `invalid_calibration`.

Operation `put_topic_calibration`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: CalibrationRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | CalibrationSaved | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/topics/{topic_id}/extensions`

Post Extension

Ask for more depth below a concept on the caller's map. Charged to the learner's budget
(or to their own key). 404 `not_found` for a topic or concept that is not theirs or not on
the map; 409 `map_not_ready` while the base map is still building; 422
`invalid_extension_depth` for more levels than the instance allows.

Operation `post_extension`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: ExtensionRequest.

| Status | Body | Meaning |
|---|---|---|
| 202 | ExtensionStarted | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/topics/{topic_id}/extensions/{extension_id}/stream`

Get Extension Stream

The children of one extension as they are accepted, then `map.done` (reload the map) or
`map.failed`. 404 `not_found` for an extension that is not the caller's or not on this topic's
map.

Operation `get_extension_stream`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `extension_id` | path | yes | string |  |
| `Last-Event-ID` | header | no | string or null | Entry id to resume after. |

| Status | Body | Meaning |
|---|---|---|
| 200 | MapStreamEvent | `text/event-stream`. Each event has `event: <type>`, a JSON `data:` line shaped like `MapStreamEvent`, and, when it came from a live build, an `id:` to resume from with `Last-Event-ID`. Lines starting with `:` are pings. |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/topics/{topic_id}/map/retry`

Post Topic Map Retry

Ask again for the map of a resolved topic after `map.failed`. `map_status` says what
happened: `started` (a new build is queued), `attached` (one is already running) or `cached`.
404 for a topic that is not yours, 409 `topic_not_resolved`, 429 `map_allowance_exceeded` and
503 `breaker_open` as for a new topic.

Operation `post_topic_map_retry`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | TopicResolved | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/topics/{topic_id}/map/stream`

Get Map Stream

Stream the topic's map: nodes and edges as they are accepted, then `map.done`.

A cached map comes from Postgres with no model call. Reconnect with `Last-Event-ID` to get
only what you missed; if the build's stream has expired you get `map.reset` and a snapshot.
404 `not_found` for a topic that is not yours; 409 `topic_not_resolved` while it waits for a
meaning.

Operation `get_map_stream`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `Last-Event-ID` | header | no | string or null | Entry id to resume after. |

| Status | Body | Meaning |
|---|---|---|
| 200 | MapStreamEvent | `text/event-stream`. Each event has `event: <type>`, a JSON `data:` line shaped like `MapStreamEvent`, and, when it came from a live build, an `id:` to resume from with `Last-Event-ID`. Lines starting with `:` are pings. |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/topics/{topic_id}/probe`

Get Probe Offer

Is the 60-second check ready? 404 for a topic that is not yours.

Operation `get_probe_offer`. Effects: read.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | ProbeOffer | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/topics/{topic_id}/probe`

Post Probe

Start the check. 403 `email_not_confirmed`, 404 for a topic that is not yours, 409
`probe_not_ready` while fewer than 3 concepts have checked questions.

Operation `post_probe`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: ProbeStartRequest.

| Status | Body | Meaning |
|---|---|---|
| 200 | ProbeOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `POST /v1/topics/{topic_id}/sense`

Post Topic Sense

Pick one of the meanings a topic offered. 403 `email_not_confirmed`, 404 for a topic that
is not yours, 409 `topic_already_resolved` when it already has a meaning, 422 `invalid_sense`
for a bad index.

Operation `post_topic_sense`. Effects: llm, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `topic_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

Request body: SenseChoice.

| Status | Body | Meaning |
|---|---|---|
| 200 | TopicResolved | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/usage`

Get Usage

This month's spend against the plan's limit, and the date it resets (UTC).

Operation `get_usage`. Effects: read.

| Status | Body | Meaning |
|---|---|---|
| 200 | Usage | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `GET /v1/verifications/{verification_id}`

Get Verification

The verification now. Polling a `preparing` one looks for questions again; an idle one is
dropped; one whose questions are all answered becomes `done`. 404 for an id that is not
yours.

Operation `get_verification`. Effects: read, write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `verification_id` | path | yes | string |  |

| Status | Body | Meaning |
|---|---|---|
| 200 | VerificationOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

### `DELETE /v1/verifications/{verification_id}`

Delete Verification

"Skip check": drop the verification. No state changes. Safe to repeat. 404 for an id that
is not yours.

Operation `delete_verification`. Effects: write.

| Parameter | In | Required | Type | Meaning |
|---|---|---|---|---|
| `verification_id` | path | yes | string |  |
| `X-Synapse-CSRF` | header | yes | string | The value of the `synapse_csrf` cookie. |

| Status | Body | Meaning |
|---|---|---|
| 200 | VerificationOut | Successful Response |
| default | Problem | Problem (RFC 9457 problem+json) |

## Schemas

### AgentEvent

The JSON of one `data:` line of an agent run stream; `type` says which.

One of: AgentRoute or AgentStep or AgentTool or AgentPartial or AgentResult or AgentStopped.

### AgentPartial

| Field | Type | Required |
|---|---|---|
| `specialist` | enum: `map`, `tutor`, `planner` | yes |
| `text` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### AgentResult

| Field | Type | Required |
|---|---|---|
| `specialist` | enum: `map`, `tutor`, `planner` | yes |
| `text` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### AgentRoute

| Field | Type | Required |
|---|---|---|
| `route` | list of enum: `map`, `tutor`, `planner` | yes |
| `type` | string | no |
| `v` | integer | no |

### AgentStep

| Field | Type | Required |
|---|---|---|
| `cost_musd` | integer | yes |
| `specialist` | enum: `map`, `tutor`, `planner` | yes |
| `step` | integer | yes |
| `type` | string | no |
| `v` | integer | no |

### AgentStopped

The end of a run. `message` is set only for `unroutable`: no specialist ran, so the plain sentence the learner reads travels here (every other answer travels as a result).

| Field | Type | Required |
|---|---|---|
| `cancelled` | boolean | yes |
| `message` | string or null | no |
| `steps` | integer | yes |
| `stop_reason` | StopReason | yes |
| `type` | string | no |
| `v` | integer | no |

### AgentTool

| Field | Type | Required |
|---|---|---|
| `result_chars` | integer | yes |
| `specialist` | enum: `map`, `tutor`, `planner` | yes |
| `step` | integer | yes |
| `tool` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### Allowance

What the learner may still start today. `available` is false for a demo account and on an instance with agents off; the counts are then still shown, and nothing can start.

| Field | Type | Required |
|---|---|---|
| `available` | boolean | yes |
| `max_runs` | integer | yes |
| `resets_at` | string | yes |
| `runs_left` | integer | yes |

### AnswerRequest

Send `selected_index` for a multiple-choice question, `text` for a free-text one. The `idempotency_key` makes a retry safe: the same key returns the first result.

| Field | Type | Required |
|---|---|---|
| `confidence` | enum: `sure`, `unsure` or null | no |
| `idempotency_key` | string | yes |
| `probe_id` | string or null | no |
| `selected_index` | integer or null | no |
| `text` | string or null | no |

### AnswerResult

`graded`: `passed` says whether the answer was right. `pending`: grading could not run; it is retried and `passed` stays null (read `GET /answers/{answer_id}` later). `failed`: grading was given up; no evidence was recorded.

| Field | Type | Required |
|---|---|---|
| `answer_id` | string | yes |
| `passed` | boolean or null | yes |
| `rubric_version` | string or null | no |
| `status` | enum: `graded`, `pending`, `failed` | yes |

### CalibrationRequest

`answers` maps a question (`goal`, `background`, `depth`) to an option id or `other`. Send 2 or 3 answers, or none to skip.

| Field | Type | Required |
|---|---|---|
| `answers` | map | no |

### CalibrationSaved

| Field | Type | Required |
|---|---|---|
| `shown_depth` | integer | yes |
| `skipped` | boolean | yes |
| `topic_id` | string | yes |

### CheckSource

The check question the learner answered.

| Field | Type | Required |
|---|---|---|
| `answered_correctly` | boolean | yes |
| `kind` | string | no |
| `question` | string | yes |

### ConfirmEmail

| Field | Type | Required |
|---|---|---|
| `token` | string | yes |

### CurrentPlanResponse

The accepted plan and the day to show now (`next_day` is null once the plan has no day from today on).

| Field | Type | Required |
|---|---|---|
| `next_day` | DayResponse or null | yes |
| `plan` | PlanResponse | yes |

### DashboardOut

| Field | Type | Required |
|---|---|---|
| `due_reviews` | integer | yes |
| `graph` | list of GraphClusterOut | yes |
| `guided` | list of GuidedStepOut | yes |
| `next_review_at` | string or null | yes |
| `next_steps` | list of NextStepOut | yes |
| `pending_grades` | list of PendingGradeOut | yes |
| `topics` | list of TopicListItem | yes |

### DayResponse

| Field | Type | Required |
|---|---|---|
| `day` | integer | yes |
| `items` | list of ItemResponse | yes |
| `on` | string or null | yes |

### DeletionRequest

| Field | Type | Required |
|---|---|---|
| `confirm` | string | yes |

### DeletionRequested

| Field | Type | Required |
|---|---|---|
| `status` | string | yes |

### DontKnowOut

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |

### DroppedEdge

| Field | Type | Required |
|---|---|---|
| `dst` | string | yes |
| `reason` | string | yes |
| `src` | string | yes |

### EmailAddress

| Field | Type | Required |
|---|---|---|
| `email` | string | yes |

### EventItem

| Field | Type | Required |
|---|---|---|
| `event` | string | yes |
| `id` | string | yes |
| `occurred_at` | string | yes |
| `result` | string | yes |

### EventList

| Field | Type | Required |
|---|---|---|
| `items` | list of EventItem | yes |
| `next_cursor` | string or null | yes |

### ExplainBackOut

`points`: one per key point, in rubric order. `start_state` and `state` are the concept's state before and after this explanation was recorded; `changed` says whether they differ.

| Field | Type | Required |
|---|---|---|
| `changed` | boolean | yes |
| `concept_id` | string | yes |
| `id` | string | yes |
| `points` | list of ExplainBackPoint | yes |
| `start_state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |

### ExplainBackPoint

| Field | Type | Required |
|---|---|---|
| `key_point_id` | string | yes |
| `misconception_id` | string or null | yes |
| `result` | enum: `covered`, `missed`, `misconception` | yes |
| `text` | string | yes |

### ExplainBackRequest

The `idempotency_key` makes a retry safe: the same key returns the first result.

| Field | Type | Required |
|---|---|---|
| `idempotency_key` | string | yes |
| `text` | string | yes |

### ExportStatus

One archive request. `expires_at` is set once it is ready (24 hours after).

| Field | Type | Required |
|---|---|---|
| `created_at` | string | yes |
| `expires_at` | string or null | no |
| `id` | string | yes |
| `ready_at` | string or null | no |
| `status` | enum: `queued`, `ready`, `failed`, `expired` | yes |

### ExtensionRequest

The only two things a "More depth" request carries. No free text: the concept is named by its id and the levels by a number.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `depth` | integer | yes |

### ExtensionStarted

`status` `running`: the children stream from `.../extensions/{extension_id}/stream`. `done`: the concept was already extended; reload the map to see its children.

| Field | Type | Required |
|---|---|---|
| `extension_id` | string | yes |
| `status` | enum: `running`, `done` | yes |

### GraphClusterOut

One topic's concepts, drawn together. A concept sits in the first cluster that holds it.

| Field | Type | Required |
|---|---|---|
| `concepts` | list of GraphNodeOut | yes |
| `name` | string | yes |
| `topic_id` | string | yes |

### GraphNodeOut

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `name` | string | yes |
| `score` | number or null | no |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |

### GuidedStepOut

A guided card of the demo account. `refresh` opens a concept whose weak prerequisite is offered for a short review; `relate` opens a concept whose explanation links back to an earlier thread.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `concept_name` | string | yes |
| `kind` | enum: `refresh`, `relate` | yes |
| `topic_id` | string | yes |

### Instance

| Field | Type | Required |
|---|---|---|
| `flags` | InstanceFlags | yes |
| `mode` | enum: `hosted`, `self_host` | yes |
| `oauth_providers` | list of enum: `github`, `google` | yes |

### InstanceFlags

What this instance offers, derived from `INSTANCE_MODE` and `FEATURE_*` overrides.

| Field | Type | Required |
|---|---|---|
| `agents` | boolean | yes |
| `billing` | boolean | yes |
| `budgets` | boolean | yes |
| `byo_keys` | boolean | yes |
| `demo` | boolean | yes |
| `email` | boolean | yes |
| `push` | boolean | yes |
| `reminders` | boolean | yes |
| `require_email_confirmation` | boolean | yes |

### ItemResponse

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `kind` | string | yes |
| `minutes` | integer | yes |
| `name` | string | yes |

### KeyOut

Metadata of a saved key. There is no field that could hold the key itself.

| Field | Type | Required |
|---|---|---|
| `added_on` | string | yes |
| `last_four` | string | yes |
| `provider` | string | yes |

### KeySave

`api_key` is the key as the learner typed it. `idempotency_key` makes a retry safe: the same key sent again returns the saved key and stores nothing new.

| Field | Type | Required |
|---|---|---|
| `api_key` | string | yes |
| `idempotency_key` | string | yes |

### MapDone

| Field | Type | Required |
|---|---|---|
| `base_map_id` | string | yes |
| `dropped_edges` | list of DroppedEdge | yes |
| `edges` | integer | yes |
| `nodes` | integer | yes |
| `type` | string | no |
| `v` | integer | no |

### MapEdge

| Field | Type | Required |
|---|---|---|
| `dst` | string | yes |
| `edge_type` | string | no |
| `src` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MapFailed

| Field | Type | Required |
|---|---|---|
| `code` | enum: `generation_failed`, `lease_expired`, `lease_lost`, `breaker_open`, `budget_exceeded`, `not_started` | yes |
| `type` | string | no |
| `v` | integer | no |

### MapNode

| Field | Type | Required |
|---|---|---|
| `depth` | integer | yes |
| `description` | string | yes |
| `name` | string | yes |
| `ref` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MapPath

The learning path as node refs in study order, prerequisites first. The root is not on it.

| Field | Type | Required |
|---|---|---|
| `order` | list of string | yes |
| `type` | string | no |
| `v` | integer | no |

### MapProgress

| Field | Type | Required |
|---|---|---|
| `edges` | integer | yes |
| `nodes` | integer | yes |
| `type` | string | no |
| `v` | integer | no |

### MapReset

Drop every node and edge shown so far: a snapshot from Postgres follows.

| Field | Type | Required |
|---|---|---|
| `type` | string | no |
| `v` | integer | no |

### MapStates

The learner's state for every node and how many Learned concepts they can reveal. It is sent once the map is stored, before `map.done`; the web app only renders it.

| Field | Type | Required |
|---|---|---|
| `known_hidden` | integer | yes |
| `nodes` | list of NodeState | yes |
| `type` | string | no |
| `v` | integer | no |

### MapStreamEvent

The JSON of one `data:` line of the map stream; `type` says which.

One of: MapNode or MapEdge or MapProgress or MapStates or MapPath or MapReset or MapDone or MapFailed.

### Me

| Field | Type | Required |
|---|---|---|
| `created_at` | string | yes |
| `email` | string | yes |
| `email_confirmed` | boolean | yes |
| `id` | string | yes |
| `is_demo` | boolean | no |

### MemoryItem

One concept the learner has evidence or memory notes on. `state` is computed by the server from the learner's evidence.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `last_activity` | string | yes |
| `misconception` | boolean | no |
| `name` | string | yes |
| `notes` | integer | yes |
| `score` | number or null | no |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `topics` | list of MemoryTopic | yes |

### MemoryList

| Field | Type | Required |
|---|---|---|
| `items` | list of MemoryItem | yes |
| `next_cursor` | string or null | yes |

### MemoryNote

A note from an earlier tutor thread. `kind`: where they learned it, an analogy that worked, or a misconception.

| Field | Type | Required |
|---|---|---|
| `created_at` | string | yes |
| `id` | string | yes |
| `kind` | enum: `learned_where`, `analogy_worked`, `misconception` | yes |
| `text` | string | yes |

### MemoryNotes

| Field | Type | Required |
|---|---|---|
| `items` | list of MemoryNote | yes |

### MemoryTopic

| Field | Type | Required |
|---|---|---|
| `name` | string | yes |
| `topic_id` | string | yes |

### MessageOut

`failed` replies keep the text that arrived; `error_code` says why they stopped.

| Field | Type | Required |
|---|---|---|
| `content` | string | yes |
| `created_at` | string | yes |
| `error_code` | string or null | yes |
| `id` | string | yes |
| `question` | QuestionOut or null | no |
| `relate` | RelateOut or null | no |
| `role` | enum: `user`, `assistant` | yes |
| `status` | enum: `complete`, `streaming`, `failed` | yes |

### MessageSource

The tutor message a chat signal was read from, in the concept's thread on a topic map.

| Field | Type | Required |
|---|---|---|
| `kind` | string | no |
| `message_id` | string | yes |
| `topic_id` | string | yes |

### MsgDelta

| Field | Type | Required |
|---|---|---|
| `message_id` | string | yes |
| `text` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MsgDone

The text is stored; the learner may send the next message.

| Field | Type | Required |
|---|---|---|
| `message_id` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MsgError

The reply stopped. What arrived is stored with status `failed`; send a retry for it.

| Field | Type | Required |
|---|---|---|
| `code` | enum: `provider_error`, `tutor_failed`, `cancelled`, `store_failed` | yes |
| `message_id` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MsgRelate

The reply builds on a familiar concept: the id of the concept and of the message it was learned in (the learner's own). Sent once, after `msg.start` and before the text.

| Field | Type | Required |
|---|---|---|
| `anchor_concept_id` | string | yes |
| `anchor_message_id` | string | yes |
| `message_id` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### MsgStart

| Field | Type | Required |
|---|---|---|
| `learner_message_id` | string | yes |
| `message_id` | string | yes |
| `thread_id` | string | yes |
| `type` | string | no |
| `v` | integer | no |

### NextStepOut

`review`: open the review session (`count` reviews are due). `start` and `continue` open the concept's thread on its topic (`topic_id`, `concept_id`).

| Field | Type | Required |
|---|---|---|
| `action` | enum: `review`, `start`, `continue` | yes |
| `concept_id` | string or null | yes |
| `concept_name` | string or null | yes |
| `count` | integer | yes |
| `kind` | enum: `learn`, `review` | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` or null | yes |
| `topic_id` | string or null | yes |

### NodeState

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `misconception` | boolean | no |
| `ref` | string | yes |
| `revealable` | boolean | no |
| `score` | number or null | no |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `visible` | boolean | yes |

### NotesDeleted

| Field | Type | Required |
|---|---|---|
| `deleted` | integer | yes |

### PasswordResetConfirm

| Field | Type | Required |
|---|---|---|
| `new_password` | string | yes |
| `token` | string | yes |

### PendingGradeOut

An answer waiting for its grade. Nothing counts for it until it is graded.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `concept_name` | string | yes |
| `created_at` | string | yes |
| `id` | string | yes |
| `topic_id` | string or null | yes |

### PlanRequest

A planning run's deadline (the last day to plan for, counted from today) and daily time.

| Field | Type | Required |
|---|---|---|
| `daily_minutes` | integer | yes |
| `due_on` | string | yes |

### PlanResponse

| Field | Type | Required |
|---|---|---|
| `accepted_at` | string or null | yes |
| `daily_minutes` | integer or null | yes |
| `days` | list of DayResponse | yes |
| `due_on` | string or null | yes |
| `goal` | string | yes |
| `id` | string | yes |
| `run_id` | string or null | yes |
| `start_on` | string or null | yes |
| `status` | string | yes |

### ProbeItemOut

One probed concept, in the order to ask. `pending` items carry their `question`. After `passed`, `inferred_concept_ids` are the prerequisites now Known; after `failed`, `opened_concept_ids` are the concepts below it that are still Unknown.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `inferred_concept_ids` | list of string | yes |
| `opened_concept_ids` | list of string | yes |
| `outcome` | enum: `pending`, `passed`, `failed`, `skipped` | yes |
| `question` | ProbeQuestion or null | yes |

### ProbeOffer

`preparing`: fewer than 3 concepts have checked questions. `ready`: offer the check. `active`: one is open (`probe` holds it). `taken`: one was finished.

| Field | Type | Required |
|---|---|---|
| `probe` | ProbeOut or null | yes |
| `ready_concepts` | integer | yes |
| `status` | enum: `preparing`, `ready`, `active`, `taken` | yes |

### ProbeOut

| Field | Type | Required |
|---|---|---|
| `id` | string | yes |
| `items` | list of ProbeItemOut | yes |
| `status` | enum: `active`, `done`, `dropped` | yes |
| `topic_id` | string | yes |

### ProbeQuestion

A question as the learner sees it: never the key or the rubric.

| Field | Type | Required |
|---|---|---|
| `id` | string | yes |
| `kind` | enum: `mcq`, `free_text` | yes |
| `level` | enum: `recall`, `apply`, `transfer` | yes |
| `options` | list of string | yes |
| `stem` | string | yes |

### ProbeStartRequest

The `idempotency_key` makes a retry safe: the same key returns the first probe.

| Field | Type | Required |
|---|---|---|
| `idempotency_key` | string | yes |

### Problem

An RFC 9457 problem. `code` is the stable contract; `errors` only on validation_failed.

| Field | Type | Required |
|---|---|---|
| `code` | string | yes |
| `detail` | string | yes |
| `errors` | list of ValidationIssue | no |
| `request_id` | string | yes |
| `status` | integer | yes |
| `title` | string | yes |
| `type` | string | yes |

### QuestionOut

A checked multiple-choice question a reply asks. Answer it at `POST /questions/{id}/answers` with `selected_index`; the key is never sent.

| Field | Type | Required |
|---|---|---|
| `id` | string | yes |
| `level` | enum: `recall`, `apply`, `transfer` | yes |
| `options` | list of string | yes |
| `stem` | string | yes |

### QuickCheckAnswer

| Field | Type | Required |
|---|---|---|
| `confidence` | enum: `sure`, `unsure` or null | no |
| `idempotency_key` | string | yes |
| `selected_index` | integer | yes |

### QuickCheckAnswerOut

| Field | Type | Required |
|---|---|---|
| `check` | QuickCheckOut | yes |
| `passed` | boolean | yes |

### QuickCheckOut

`status`: `preparing` (questions are being made; poll `GET`), `active`, `done` or `dropped`. `position` is the question to show next, 1-based ("2 of 4"). `start_state` and `state` are the concept's state when the check began and now; `changed` says whether they differ. `score` is the mastery to show (0 to 1), or null while the concept is Unknown.

| Field | Type | Required |
|---|---|---|
| `changed` | boolean | yes |
| `concept_id` | string | yes |
| `id` | string | yes |
| `position` | integer | yes |
| `questions` | list of QuickCheckQuestion | yes |
| `score` | number or null | yes |
| `start_state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `status` | enum: `preparing`, `active`, `done`, `dropped` | yes |
| `total` | integer | yes |

### QuickCheckQuestion

A question as the learner sees it: never the key. `passed` is null until it is graded.

| Field | Type | Required |
|---|---|---|
| `id` | string | yes |
| `kind` | enum: `mcq`, `free_text` | yes |
| `level` | enum: `recall`, `apply`, `transfer` | yes |
| `options` | list of string | yes |
| `passed` | boolean or null | yes |
| `stem` | string | yes |

### QuickCheckStart

The `idempotency_key` makes a retry safe: the same key returns the first check.

| Field | Type | Required |
|---|---|---|
| `idempotency_key` | string | yes |

### RatingOut

| Field | Type | Required |
|---|---|---|
| `block_id` | string or null | yes |
| `rating` | enum: `helpful`, `not_helpful` | yes |

### RatingRequest

Rate a finished tutor message, or one analogy block in it (`block_id`). The `idempotency_key` makes a retry safe: the same key returns the first rating. To change a rating, send the other value with a new key; the newest rating counts.

| Field | Type | Required |
|---|---|---|
| `block_id` | string or null | no |
| `idempotency_key` | string | yes |
| `rating` | enum: `helpful`, `not_helpful` | yes |

### RefreshOfferItem

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `name` | string | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |

### RefreshOfferOut

The weak prerequisite to refresh before this concept, or null. `state` is its state now (Fading, or below the mastery threshold). Only the learner's own prerequisites are named.

| Field | Type | Required |
|---|---|---|
| `offer` | RefreshOfferItem or null | yes |

### RefreshReviewOut

The one review of the prerequisite for the refresh, or null when it is not due, is waiting for a grade, or has no question to serve. The grading fields follow the review session.

| Field | Type | Required |
|---|---|---|
| `grading_available` | boolean | yes |
| `grading_resets_on` | string or null | yes |
| `item` | ReviewItem or null | yes |

### RelateFeedbackRequest

Call a reply's relate callout not helpful. The `idempotency_key` makes a retry safe.

| Field | Type | Required |
|---|---|---|
| `idempotency_key` | string | yes |

### RelateOut

A reply's relate callout: the familiar concept it builds on, and the message it was learned in (one of the caller's own). `topic_*` name a topic of the caller's that holds the concept, if any, so the panel can say when it is another topic.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `concept_name` | string | yes |
| `message_id` | string | yes |
| `topic_id` | string or null | yes |
| `topic_name` | string or null | yes |

### RemindersOut

| Field | Type | Required |
|---|---|---|
| `enabled` | boolean | yes |
| `hour` | integer | yes |
| `timezone` | string | yes |

### RemindersPatch

Send the fields to change; leave the others out.

| Field | Type | Required |
|---|---|---|
| `enabled` | boolean or null | no |
| `hour` | integer or null | no |
| `timezone` | string or null | no |

### ResetRequest

`confirm` is the word `delete`, as the learner typed it. The `idempotency_key` makes a retry safe: the same key returns the first reset and writes nothing.

| Field | Type | Required |
|---|---|---|
| `confirm` | string | yes |
| `idempotency_key` | string | yes |

### ResetStatus

One memory reset. `queued` while it runs, `done` once every concept is back to Unknown, `failed` when it could not finish (nothing was deleted; ask again).

| Field | Type | Required |
|---|---|---|
| `created_at` | string | yes |
| `ended_at` | string or null | no |
| `id` | string | yes |
| `status` | enum: `queued`, `done`, `failed` | yes |

### ReviewAnswerOut

`status`: `graded` (the card is rescheduled now), `pending` (the grade waits for the model; no evidence yet, the review stays due) or `failed`. `state` is the concept's state now.

| Field | Type | Required |
|---|---|---|
| `answer_id` | string | yes |
| `passed` | boolean or null | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `status` | enum: `graded`, `pending`, `failed` | yes |

### ReviewAnswerRequest

Send `selected_index` for a multiple-choice question, `text` for a free-text one. The `idempotency_key` makes a retry safe: the same key returns the first result.

| Field | Type | Required |
|---|---|---|
| `confidence` | enum: `sure`, `unsure` or null | no |
| `idempotency_key` | string | yes |
| `selected_index` | integer or null | no |
| `text` | string or null | no |

### ReviewItem

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `concept_name` | string | yes |
| `last_reviewed_days_ago` | integer | yes |
| `question` | ReviewQuestion | yes |
| `start_state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |
| `topic_name` | string or null | yes |

### ReviewQuestion

A question as the learner sees it: never the key or the rubric.

| Field | Type | Required |
|---|---|---|
| `id` | string | yes |
| `kind` | enum: `mcq`, `free_text` | yes |
| `level` | enum: `recall`, `apply`, `transfer` | yes |
| `options` | list of string | yes |
| `stem` | string | yes |

### ReviewSessionOut

`due_total` counts every due review; `items` are the ones this session covers, most overdue first, at most `cap`. `left_out` are due reviews with no question to serve now (they stay due). When `grading_available` is false only multiple-choice questions are served, and `grading_resets_on` is the day written answers come back (null when no model is configured).

| Field | Type | Required |
|---|---|---|
| `cap` | integer | yes |
| `due_total` | integer | yes |
| `grading_available` | boolean | yes |
| `grading_resets_on` | string or null | yes |
| `items` | list of ReviewItem | yes |
| `left_out` | integer | yes |
| `next_due_at` | string or null | yes |

### ReviewSummaryOut

| Field | Type | Required |
|---|---|---|
| `due` | integer | yes |
| `next_due_at` | string or null | yes |

### RunRequest

The learner's request and a key that makes a retry safe. The same key returns the run it made, and holds nothing new. `concept_id` is the concept the run is about (the tutor needs one); an unknown concept is 404. `plan` gives a planning run its deadline and daily time.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string or null | no |
| `idempotency_key` | string | yes |
| `plan` | PlanRequest or null | no |
| `request` | string | yes |

### RunStarted

| Field | Type | Required |
|---|---|---|
| `run_id` | string | yes |
| `status` | enum: `queued`, `running`, `finished` | yes |

### RunState

| Field | Type | Required |
|---|---|---|
| `cancelled` | boolean | yes |
| `plan_id` | string or null | no |
| `route` | list of string | yes |
| `run_id` | string | yes |
| `status` | enum: `queued`, `running`, `finished` | yes |
| `stop_reason` | string or null | yes |

### ScoreEvent

One event that changed the score. `effect` is signed; `raised` gives the direction when it rounds to 0. `source` is null when the event has none (a self-report, an inferred pass).

| Field | Type | Required |
|---|---|---|
| `effect` | number | yes |
| `occurred_at` | string | yes |
| `passed` | boolean | yes |
| `raised` | boolean | yes |
| `signal` | enum: `self_report`, `check_answer`, `probe_answer`, `inferred_pass`, `chat_signal`, `downstream_mistake`, `review`, `quick_check`, `explain_back` | yes |
| `source` | MessageSource or CheckSource or null | yes |

### ScoreExplanation

`score` is 0 to 1. `events` are newest first and their effects add up to `score`. `misconception`: a flag is open on this concept.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `config_version` | string | yes |
| `events` | list of ScoreEvent | yes |
| `misconception` | boolean | yes |
| `score` | number | yes |
| `state` | enum: `unknown`, `learning`, `fading`, `learned` | yes |

### SelfReportRequest

The `idempotency_key` makes a retry safe: the same key returns the first result.

| Field | Type | Required |
|---|---|---|
| `idempotency_key` | string | yes |

### SendMessageRequest

Either `content` (a new message) or `retry_message_id` (the failed reply to continue).

| Field | Type | Required |
|---|---|---|
| `content` | string or null | no |
| `retry_message_id` | string or null | no |

### SenseChoice

| Field | Type | Required |
|---|---|---|
| `index` | integer | yes |

### SenseOption

| Field | Type | Required |
|---|---|---|
| `description` | string | yes |
| `index` | integer | yes |
| `name` | string | yes |

### SessionItem

| Field | Type | Required |
|---|---|---|
| `country` | string or null | yes |
| `created_at` | string | yes |
| `current` | boolean | yes |
| `device` | string | yes |
| `id` | string | yes |
| `last_seen_at` | string | yes |

### SessionList

| Field | Type | Required |
|---|---|---|
| `items` | list of SessionItem | yes |
| `next_cursor` | string or null | yes |

### SignIn

| Field | Type | Required |
|---|---|---|
| `email` | string | yes |
| `password` | string | yes |

### SignUp

| Field | Type | Required |
|---|---|---|
| `email` | string | yes |
| `password` | string | yes |

### StateCountsOut

Concepts on the topic's map by state, in the order the progress bar shows them. They add up to `total`.

| Field | Type | Required |
|---|---|---|
| `fading` | integer | yes |
| `learned` | integer | yes |
| `learning` | integer | yes |
| `total` | integer | yes |
| `unknown` | integer | yes |

### Status

`breaker_open` is true while uncached LLM calls on the instance key are stopped. `resets_at` is when the day's spend starts again from zero (the next UTC midnight).

| Field | Type | Required |
|---|---|---|
| `breaker_open` | boolean | yes |
| `resets_at` | string | yes |

### StopReason

One of: enum: `done`, `max_steps`, `budget`, `deadline`, `repeat`, `refused`, `breaker_open`, `unroutable`, `error`.

### StreakOut

Consecutive local days with a completed check or review, ending today (or yesterday while today has none yet).

| Field | Type | Required |
|---|---|---|
| `days` | integer | yes |

### ThreadOut

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `id` | string | yes |
| `messages` | list of MessageOut | yes |

### TopicList

| Field | Type | Required |
|---|---|---|
| `items` | list of TopicListItem | yes |

### TopicListItem

`topic_id` opens the map (`/topics/{topic_id}/map/stream`). `map_ready` is false while the map is still being built, and the counts are then zero.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string | yes |
| `counts` | StateCountsOut | yes |
| `created_at` | string | yes |
| `map_ready` | boolean | yes |
| `name` | string | yes |
| `topic_id` | string | yes |

### TopicRequest

| Field | Type | Required |
|---|---|---|
| `text` | string | yes |

### TopicResolved

`resolved`: `concept_id` and `name` are set, and `map_status` says what happened to the map: `cached` (it exists), `started` (a build was queued) or `attached` (one is running). `needs_sense`: pick one of `senses`. Read the map from `/topics/{topic_id}/map/stream`.

| Field | Type | Required |
|---|---|---|
| `concept_id` | string or null | yes |
| `map_status` | enum: `cached`, `started`, `attached` or null | no |
| `name` | string or null | yes |
| `senses` | list of SenseOption | yes |
| `status` | enum: `resolved`, `needs_sense` | yes |
| `topic_id` | string | yes |

### TutorStreamEvent

The JSON of one `data:` line of a tutor reply stream; `type` says which.

One of: MsgStart or MsgRelate or MsgDelta or MsgDone or MsgError.

### UnsubscribeRequest

| Field | Type | Required |
|---|---|---|
| `token` | string | yes |

### Usage

Whole micro-USD (1_000_000 = $1). `limit_micro_usd` is null when this instance runs no budgets (self-host), and then `used_micro_usd` is 0.

| Field | Type | Required |
|---|---|---|
| `limit_micro_usd` | integer or null | yes |
| `reduced` | boolean | no |
| `resets_on` | string | yes |
| `used_micro_usd` | integer | yes |

### ValidationIssue

Where a value was wrong and what kind of wrong; never the value or a message.

| Field | Type | Required |
|---|---|---|
| `loc` | list of string or integer | yes |
| `type` | string | yes |

### VerificationOut

`status`: `preparing` (questions are being made; poll `GET`), `verifying`, `done` or `dropped`. `chip` is the words for the concept's chip ("Preparing questions", "Verifying"), or null. `questions` holds the two asked questions once there are any.

| Field | Type | Required |
|---|---|---|
| `chip` | string or null | yes |
| `concept_id` | string | yes |
| `id` | string | yes |
| `questions` | list of VerificationQuestion | yes |
| `status` | enum: `preparing`, `verifying`, `done`, `dropped` | yes |

### VerificationQuestion

A question as the learner sees it: never the key or the rubric.

| Field | Type | Required |
|---|---|---|
| `answered` | boolean | yes |
| `id` | string | yes |
| `kind` | enum: `mcq`, `free_text` | yes |
| `level` | enum: `recall`, `apply`, `transfer` | yes |
| `options` | list of string | yes |
| `stem` | string | yes |
