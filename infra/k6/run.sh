#!/usr/bin/env bash
# Runs the k6 load test against a fresh compose stack on this machine, then writes the report.
#
# The stack answers every LLM call from the recorded replies, after LLM_FIXTURE_LATENCY_MS. Secrets
# are random and live in a temporary folder that is removed at the end. Results go to
# infra/k6/results (summary.json, report.md, stack.log on failure).
#
# Needs Docker with the compose plugin, openssl and python3. The k6 container joins the stack's
# network and calls Caddy there, so it works the same on Linux, macOS and Windows.
#
#   bash infra/k6/run.sh                       # 2 minutes per scenario, 800 ms model latency
#   DURATION=30s LLM_FIXTURE_LATENCY_MS=500 bash infra/k6/run.sh

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
K6_IMAGE="${K6_IMAGE:-grafana/k6:2.4.0}"
PORT="${HTTP_PORT:-8080}"
DURATION="${DURATION:-2m}"
LATENCY="${LLM_FIXTURE_LATENCY_MS:-800}"
PROJECT="synapse-load"
RESULTS="$ROOT/infra/k6/results"
RUN_ID="$(date -u +%Y%m%d%H%M%S)"
WORK="$(mktemp -d)"
ENV_FILE="$WORK/env"
COMPOSE=(docker compose -p "$PROJECT" --env-file "$ENV_FILE"
  -f "$ROOT/infra/compose/docker-compose.yml" -f "$ROOT/infra/k6/compose.load.yml")

stack_down() {
  SYNAPSE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
}

cleanup() {
  # KEEP_STACK=1 leaves the stack running after the run, to look at it.
  if [ "${KEEP_STACK:-0}" != 1 ]; then
    stack_down
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

write_env() {
  local pg api_secret export_secret user_ref
  pg="$(openssl rand -hex 16)"
  user_ref="$(openssl rand -hex 32)"
  export_secret="$(openssl rand -hex 32)"
  api_secret="$pg"
  cat > "$ENV_FILE" <<ENV
INSTANCE_MODE=self_host
POSTGRES_PASSWORD=$pg
ADMIN_DATABASE_URL=postgresql+asyncpg://postgres:$pg@postgres:5432/synapse
DATABASE_URL=postgresql+asyncpg://synapse_app:$api_secret-app@postgres:5432/synapse
MIGRATE_DATABASE_URL=postgresql+asyncpg://synapse_migrate:$api_secret-migrate@postgres:5432/synapse
CONTENT_DATABASE_URL=postgresql+asyncpg://synapse_content:$api_secret-content@postgres:5432/synapse
SCHED_DATABASE_URL=postgresql+asyncpg://synapse_sched:$api_secret-sched@postgres:5432/synapse
MAINT_DATABASE_URL=postgresql+asyncpg://synapse_maint:$api_secret-maint@postgres:5432/synapse
REDIS_URL=redis://redis:6379/0
USER_REF_SECRET=$user_ref
EXPORT_LINK_SECRET=$export_secret
WEB_BASE_URL=http://localhost:$PORT
SITE_ADDRESS=http://caddy
HTTP_PORT=$PORT
HTTPS_PORT=$((PORT + 1))
COOKIE_SECURE=false
ANTHROPIC_API_KEY=
LLM_PROVIDER=fixture
LLM_FIXTURE_LATENCY_MS=$LATENCY
ENV
}

mkdir -p "$RESULTS"
rm -f "$RESULTS/summary.json" "$RESULTS/report.md" "$RESULTS/stack.log"
write_env
# A leftover stack from an interrupted run keeps its volumes, and Postgres keeps the password it
# was first given, so start from no volumes at all.
stack_down

echo "Building the images (api serves the api, worker, beat and migrate services)..."
SYNAPSE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" build api web

echo "Starting the stack on port $PORT (fixture replies, ${LATENCY} ms latency)..."
if ! SYNAPSE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" up --detach --wait --wait-timeout 1500; then
  SYNAPSE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" logs --no-color --tail 5000 > "$RESULTS/stack.log" 2>&1 || true
  echo "The stack did not come up. Its last log lines are in $RESULTS/stack.log."
  exit 1
fi

# The k6 container joins the stack's network and reaches Caddy by its service name. Caddy serves
# the name in SITE_ADDRESS, so the request's Host header matches it. On Git Bash for Windows the
# mount needs the Windows form of the path, and MSYS_NO_PATHCONV keeps Git Bash from rewriting
# the container paths.
K6_DIR="$(cygpath -w "$ROOT/infra/k6" 2>/dev/null || printf '%s' "$ROOT/infra/k6")"
k6_status=0
MSYS_NO_PATHCONV=1 docker run --rm --network "${PROJECT}_default" --user "$(id -u):$(id -g)" \
  -v "$K6_DIR:/work" -w /work \
  -e BASE_URL="http://caddy/api" \
  -e DURATION="$DURATION" \
  -e RUN_ID="$RUN_ID" \
  "$K6_IMAGE" run scenarios.js || k6_status=$?

commit="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
report_status=0
python3 "$ROOT/infra/k6/report.py" "$RESULTS/summary.json" --out "$RESULTS/report.md" \
  --meta "commit=$commit" \
  --meta "run=$RUN_ID" \
  --meta "scenario duration=$DURATION" \
  --meta "fixture model latency=${LATENCY} ms" \
  --meta "k6=$K6_IMAGE" || report_status=$?

if [ "$k6_status" -ne 0 ] || [ "$report_status" -ne 0 ]; then
  SYNAPSE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" logs --no-color --tail 5000 > "$RESULTS/stack.log" 2>&1 || true
  echo "Load test failed (k6 exit $k6_status, report exit $report_status)."
  exit 1
fi
echo "Load test passed. Report: infra/k6/results/report.md"
