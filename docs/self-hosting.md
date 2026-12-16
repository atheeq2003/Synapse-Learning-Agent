# Self-hosting Synapse

This guide runs Synapse on one machine with Docker Compose: install it, upgrade it, back it up and
restore it. Everything runs from a checkout of this repository. The compose stack is in
[`infra/compose`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/infra/compose/docker-compose.yml).

Your learning data lives in the stack's Postgres database. Back it up before every upgrade, and keep
backups for **30 days or less**: a backup holds personal data (password hashes, sessions and
learning records), so store it encrypted and off the machine.

## What you need

- Docker Engine with the Compose plugin (`docker compose version` must work).
- A domain name pointing at the machine, or `localhost` for a trial on your own computer. Caddy
  gets a public certificate for a domain on ports 80 and 443.
- An LLM provider key, or `LLM_PROVIDER=fixture` to try the app with recorded replies and no key.

The stack has no email. With `INSTANCE_MODE=self_host`, email is off: new accounts are confirmed at
once, and nobody can reset a password from a link. Use the operator reset described below.

## Install

From the repository root:

```sh
cp .env.example .env
```

Fill in `.env`. Every value the stack needs is in that file, with a comment. At least:

| Setting | What to put |
|---------|-------------|
| `POSTGRES_PASSWORD` | a long random password, the same one as in `ADMIN_DATABASE_URL` |
| `ADMIN_DATABASE_URL`, `DATABASE_URL`, `MIGRATE_DATABASE_URL`, `CONTENT_DATABASE_URL`, `SCHED_DATABASE_URL`, `MAINT_DATABASE_URL` | the role URLs, with the same passwords; the host is `postgres` |
| `REDIS_URL` | `redis://redis:6379/0` |
| `USER_REF_SECRET`, `EXPORT_LINK_SECRET` | random strings of 32 characters or more |
| `WEB_BASE_URL`, `SITE_ADDRESS` | the address people open, for example `https://learn.example.com` |
| `ANTHROPIC_API_KEY` | your provider key (or leave it empty and set `LLM_PROVIDER=fixture`) |

Keep `.env` out of version control. The stack refuses to start, and names the missing value, when
a required setting is empty.

Start the stack:

```sh
docker compose --env-file .env -f infra/compose/docker-compose.yml up --build -d
```

The first start builds the images and then runs `migrate` once, which sets up the database roles
and the schema. Check that every service is healthy:

```sh
docker compose --env-file .env -f infra/compose/docker-compose.yml ps
```

Open `WEB_BASE_URL` in a browser and sign up.

## Upgrade

An upgrade takes three steps. The migrate service upgrades the schema before the new API starts,
so you do not run any migration by hand.

1. Back up the stack (see below).
2. Get the new release: `git fetch --tags && git checkout <new tag>`.
3. Rebuild and start:

   ```sh
   docker compose --env-file .env -f infra/compose/docker-compose.yml up --build -d
   ```

Your `.env` and the Docker volumes stay as they are. If the upgrade fails, restore the backup you
took in step 1 (see Restore) and report the failure with the output of `docker compose logs`.

## Back up

With the stack running, from the repository root:

```sh
bash infra/compose/backup.sh /srv/synapse-backups
```

It writes two files, named with the UTC time:

- `synapse-<time>.dump`: the whole database.
- `tombstones-<time>.txt`: the accounts that have been deleted, one reference per line. It holds no
  user ids and no personal data.

Keep the two files together. A backup taken before an account was deleted brings that account back
when it is restored, which is why the tombstone list matters (see Restore).

Keep a copy of `.env` with the backups too, in the same encrypted store. The tombstone list names
accounts by a keyed hash, with the key `USER_REF_SECRET` from `.env`. A restore on a machine with a
different key cannot match the deleted accounts, so they would not be deleted again.

To back up every night, add a line to the machine's crontab (`crontab -e`):

```cron
15 3 * * * cd /opt/synapse && bash infra/compose/backup.sh /srv/synapse-backups
```

Delete backups after **30 days or less**. Copy them off the machine and encrypt them there. Test a
restore on a second machine now and then; a backup you have never restored is not yet a backup.

## Restore

Restore from a backup, with the newest tombstone list you have:

```sh
bash infra/compose/restore.sh /srv/synapse-backups/synapse-<time>.dump /srv/synapse-backups/tombstones-<time>.txt
```

Use the newest `tombstones-*.txt` you have, even when you restore an older dump. It may come from a
later backup, or from a copy you kept off the machine. Restore with the same `.env` (the same
`USER_REF_SECRET`) that the backup was taken with.

The script does this, in order, and stops with a message if a step fails:

1. Stops the `api`, `worker` and `beat` services. Caddy and the web app keep running.
2. Loads the dump into a new database, then swaps it in for `synapse`. The old database is kept
   under a new name, which the script prints.
3. Runs the migrate service, which upgrades an older backup to the current schema.
4. Deletes again every account on the tombstone list, and every account that the restored database
   records as deleted. An account deleted after the backup was taken is removed again, so deleted
   people do not come back after a restore.
5. Starts `api`, `worker` and `beat` and waits until they are healthy.

When you have checked the restored data, drop the old database. The script prints the command.

Restoring takes the learning data back to the moment of the backup: anything written after it is
lost. Export your memory from the app before a planned restore if you need it.

## Reset a password

When email is off, an account owner who forgets a password cannot get a reset link. Reset it from
the operator command line. It runs in the `migrate` service, which holds the database settings the
command needs, and starts a new container for the command only:

```sh
docker compose --env-file .env -f infra/compose/docker-compose.yml run --rm --no-deps migrate \
    synapse users reset-password --email learner@example.com
```

The command asks for the new password without echoing it (12 to 128 characters). It signs the
account out everywhere and records the action in the audit log as an operator action. Tell the
owner the new password through a channel you trust, and ask them to change it after signing in.

## Logs and status

```sh
docker compose --env-file .env -f infra/compose/docker-compose.yml logs --tail 100 api
docker compose --env-file .env -f infra/compose/docker-compose.yml ps
```

The API reports its health at `/api/readyz`. It answers 200 only when Postgres, Redis, the schema
and the embedding model all check out.
