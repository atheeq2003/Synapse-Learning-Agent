#!/usr/bin/env bash
# Restore a Synapse backup into the compose stack, then delete again the accounts it brings back
# that were deleted after it was taken.
#
# Run it from the repository root, where .env is:
#
#   bash infra/compose/restore.sh BACKUP.dump TOMBSTONES.txt
#
# Pass the newest tombstone list you have (the one taken with the newest backup, or one kept off the
# machine since), not necessarily the one from the backup you restore. The database the dump is
# loaded into replaces `synapse`; the old one is kept under a new name (printed at the end) until
# you drop it. The stack's api, worker and beat stop for the restore and start again at the end.
#
# Environment (optional): SYNAPSE_ENV_FILE (default .env), SYNAPSE_COMPOSE_FILE (default
# infra/compose/docker-compose.yml). COMPOSE_PROJECT_NAME is read by docker compose itself.

set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "usage: $0 BACKUP.dump TOMBSTONES.txt" >&2
    exit 2
fi

dump=$1
tombstones=$2
env_file=${SYNAPSE_ENV_FILE:-.env}
compose_file=${SYNAPSE_COMPOSE_FILE:-infra/compose/docker-compose.yml}
compose=(docker compose --env-file "$env_file" -f "$compose_file")
stamp=$(date -u +%Y%m%dT%H%M%SZ)
previous="synapse_before_restore_$stamp"

for file in "$dump" "$tombstones"; do
    if [ ! -f "$file" ]; then
        echo "not a file: $file" >&2
        exit 2
    fi
done

step=""
trap 'echo "Restore stopped during: $step. The api, worker and beat services may be stopped;" >&2
      echo "fix the cause and run this script again, or start them with: ${compose[*]} up -d" >&2
      echo "If the databases were already swapped, the previous one is named $previous." >&2' ERR

step="stopping api, worker and beat"
"${compose[@]}" stop api worker beat

step="loading the dump into a new database"
# A scratch database left by an earlier failed run is dropped first.
"${compose[@]}" exec -T postgres psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS synapse_restore" -c "CREATE DATABASE synapse_restore"
"${compose[@]}" exec -T postgres pg_restore -U postgres -d synapse_restore \
    --exit-on-error < "$dump"

step="swapping the databases"
"${compose[@]}" exec -T postgres psql -U postgres -d postgres -v ON_ERROR_STOP=1 <<SQL
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
    WHERE datname = 'synapse' AND pid <> pg_backend_pid();
ALTER DATABASE synapse RENAME TO $previous;
ALTER DATABASE synapse_restore RENAME TO synapse;
SQL

# The migrate service upgrades a backup from an older release, and sets the roles up again.
step="migrating the restored schema"
"${compose[@]}" run -T --rm --no-deps migrate

# Accounts deleted after this backup was taken come back with it: delete them again.
step="deleting again the accounts on the tombstone list"
"${compose[@]}" run -T --rm --no-deps migrate \
    synapse maint reapply-deletions --tombstones - < "$tombstones"

step="starting api, worker and beat"
"${compose[@]}" up -d --wait api worker beat

echo "Restore done. The previous database is kept as $previous."
echo "Drop it once you have checked the restored data:"
echo "  ${compose[*]} exec postgres psql -U postgres -d postgres -c 'DROP DATABASE $previous'"
