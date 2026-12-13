#!/usr/bin/env bash
# Back up a self-hosted Synapse stack: the database and the deletion tombstone list.
#
# Run it from the repository root, where .env is, while the stack is up:
#
#   bash infra/compose/backup.sh BACKUP_DIR
#
# It writes two files named with the UTC time: synapse-<time>.dump (pg_dump, custom format) and
# tombstones-<time>.txt (one user reference per line, the deleted accounts). Keep the pair
# together. Both hold personal data (password hashes, session digests, learning records): store
# them encrypted and off the machine, and delete them after 30 days or less.
#
# Environment (optional): SYNAPSE_ENV_FILE (default .env), SYNAPSE_COMPOSE_FILE (default
# infra/compose/docker-compose.yml). COMPOSE_PROJECT_NAME is read by docker compose itself.

set -euo pipefail
# The files are readable by their owner only, whatever the shell's default permissions are.
umask 077

if [ "$#" -ne 1 ]; then
    echo "usage: $0 BACKUP_DIR" >&2
    exit 2
fi

backup_dir=$1
env_file=${SYNAPSE_ENV_FILE:-.env}
compose_file=${SYNAPSE_COMPOSE_FILE:-infra/compose/docker-compose.yml}
compose=(docker compose --env-file "$env_file" -f "$compose_file")
# A random suffix keeps two backups started in the same second apart.
stamp="$(date -u +%Y%m%dT%H%M%SZ)-$RANDOM"
dump="$backup_dir/synapse-$stamp.dump"
tombstones="$backup_dir/tombstones-$stamp.txt"

mkdir -p "$backup_dir"
if [ -e "$dump" ] || [ -e "$tombstones" ]; then
    echo "not overwriting existing backup files: $dump" >&2
    exit 1
fi
# A failed run leaves no half-written pair behind.
trap 'rm -f "$dump" "$tombstones"' ERR

# The official Postgres image lets its own superuser in over the local socket, so no password.
"${compose[@]}" exec -T postgres pg_dump -U postgres -d synapse --format=custom > "$dump"
"${compose[@]}" exec -T postgres psql -U postgres -d synapse -At -v ON_ERROR_STOP=1 \
    -c "SELECT user_ref FROM deletion_tombstones ORDER BY user_ref" > "$tombstones"

echo "Backup written: $dump and $tombstones"
