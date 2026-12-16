# Export archive schema

A learner can download everything Synapse holds about their learning as one JSON file. This page
describes that file. The current schema version is `export_version: 1`.

## Getting an archive

1. `POST /v1/exports` asks for an archive. It answers `202` with the export's `id` and `status`
   `queued`. A second request while one is being prepared returns that same export.
2. `GET /v1/exports/{id}` reports `queued`, `ready`, `failed` or `expired`. A ready export has
   `expires_at`, 24 hours after it became ready.
3. `GET /v1/exports/{id}/download` records the download in the access log and redirects to a link
   that is valid for five minutes. Open the link again after it expires by calling the download
   route again. After `expires_at` the route answers `410 export_expired`; request a new export.

## Document shape

```json
{
  "export_version": 1,
  "generated_at": "2026-12-08T10:00:00+00:00",
  "sections": {
    "account": [],
    "topics": [],
    "knowledge_states": [],
    "evidence_log": [],
    "episodic_entries": [],
    "tutor_threads": [],
    "misconception_flags": [],
    "agent_runs": [],
    "agent_steps": [],
    "study_plans": []
  }
}
```

Every section is always present. A section with nothing to show is an empty list. Timestamps are
ISO 8601 in UTC. Within the file, only the learner's own rows appear: no other learner's ids, and
no internal identifiers, provider accounts, model names, prompts, traces or error text.

## Sections

| Section | What one item holds |
|---|---|
| `account` | One item: `created_at`, when the account was created. |
| `topics` | Each topic the learner started: `topic` (the text they typed), `status` (`needs_sense` or `resolved`), `concept` (the concept it resolved to, if any) and `created_at`. |
| `knowledge_states` | Each concept the learner has a state on: `concept`, `state` (`unknown` or `known`) and `updated_at`. |
| `evidence_log` | The evidence events in order: `seq`, `concept`, `kind` (for example `check_answer`, `probe_answer`, `self_report`, `inferred_pass`, `chat_signal`, `memory_edit`), `passed` (true or false) and `occurred_at`. |
| `episodic_entries` | The memory notes that are still kept: `kind` (`learned_where`, `analogy_worked`, `misconception` or `rating`), `concept`, `payload` (the note's text and fields) and `created_at`. Notes the learner deleted are left out. |
| `tutor_threads` | One item per tutor thread: `concept`, `started_at` and `messages`, each with `role` (`user` or `assistant`), `content` and `created_at`. Only finished messages are included. |
| `misconception_flags` | Open misconception flags: `concept` and `misconception` (the id of the misconception on the rubric). A flag closes when a later answer on the same key point is correct. |
| `agent_runs` | One item per agent run the learner started: `route` (the specialists that ran), `status`, `stop_reason`, `answer` (the text the run returned, if any), `cost_micro_usd`, `created_at` and `updated_at`. The request text is not kept in the database, so it is not here. |
| `agent_steps` | One item per model call inside a run: `run_id`, `step`, `specialist`, `tool` (the tool the step ran, if any), `result_chars`, `input_tokens`, `output_tokens`, `cost_micro_usd` and `created_at`. It holds no text. |
| `study_plans` | One item per study plan the learner was offered: `goal`, `due_on`, `daily_minutes`, `status` (`proposed`, `accepted` or `discarded`), `start_on`, `accepted_at`, `plan` (the days and their items) and `created_at`. |

## Retention

An archive is kept for 24 hours after it is ready. After that it is deleted and the export's status
becomes `expired`. Deleting the account removes the export rows; archives still in storage are
removed when they expire.

## Compatibility

The `export_version` number changes when a section or field is removed or changes meaning. Adding
a new field or section is not a new version. Readers should ignore fields and sections they do not
know.
