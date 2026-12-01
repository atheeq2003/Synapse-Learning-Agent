# Synapse API

FastAPI app and workers. Setup and commands are in the root [README](../../README.md).

## HTTP API

- **Versioned paths.** Every documented route is under `/v1`. The OpenAPI document is served at
  `/v1/openapi.json` and the interactive docs at `/v1/docs`. Only the health probes `/livez` and
  `/readyz` live at the root, outside the document.
- **One error shape.** Every error response is RFC 9457 `application/problem+json`:

  | Field | Meaning |
  |-------|---------|
  | `type` | `urn:synapse:problem:<code>` |
  | `title` | The HTTP status phrase, for example `Not Found` |
  | `status` | The HTTP status code |
  | `detail` | A fixed, safe sentence; never exception text or user input |
  | `request_id` | The same id as the `X-Request-ID` response header |
  | `code` | Stable snake_case code to branch on, for example `not_found`, `validation_failed`, `internal_error` |
  | `errors` | Only on `validation_failed`: a list of `{loc, type}` (no messages, no input) |

  Services raise subclasses of `synapse.errors.DomainError` (a `code` and a `detail` each), never
  `HTTPException`. `synapse/http/problems.py` maps each code to its HTTP status, once; a test fails
  for any domain error without a mapping.
- **Effects.** Every route declares what it may do with `openapi_extra=effects(...)` from
  `synapse/http/effects.py`: one or more of `read`, `write`, `llm`. They appear as
  `x-synapse-effects` in the OpenAPI document, and a test fails for any route without them.
- **Instance flags.** `GET /v1/instance` returns the mode, eight feature flags and the sign-in
  providers. Flags follow `INSTANCE_MODE` (all on for `hosted`, all off for `self_host`); set
  `FEATURE_<NAME>=true|false` to override one (see `.env.example`).

### Regenerate the client

`packages/api-client` holds the OpenAPI document and TypeScript types generated from it. After any
route or model change, run from the repository root:

```sh
cd apps/api && uv run synapse openapi --output ../../packages/api-client/openapi.json
cd ../.. && npm run generate -w @synapse/api-client
```

Commit both files. CI regenerates them and fails if they differ from the committed copies.
