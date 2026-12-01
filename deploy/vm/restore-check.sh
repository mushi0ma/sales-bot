#!/usr/bin/env bash
# Restores a backup (deploy/vm/backup.sh) into an empty throwaway copy and checks that it works, without touching
# the live stack:  bash /srv/salesbot/deploy/vm/restore-check.sh [backup time, e.g. 20261130T213224Z; the latest by default]
#
# The copy runs in containers named rc-* on a docker network without internet (--internal), from the same images as
# the live stack, databases on tmpfs; everything is removed at the end, also on failure. What it checks:
#   Postgres   each dump restores into a fresh server with no errors; every table is there, its rows compared with
#              the live database (rows written since the backup show up as a difference, not as a failure)
#   SQLite     every service database passes integrity_check, rows compared with the live one, file owners kept
#   apps       Chatwoot reads the copy (rails runner: counts, no pending migration, every attachment's file present);
#              agents boots on it (role provisioning, migrations, /api/health); Twenty boots on it and its API,
#              asked with the live API key, returns the restored people and companies (the encryption key and app
#              secret from Secret Manager still fit)
# Exit code 0 only when nothing failed. Nothing secret is printed: env files go to a 700 directory, keys by stdin.
set -uo pipefail
root=/srv/salesbot
source "$root/deploy/gcp.env"
cd "$root/stack"
ts="${1:-$(gcloud storage ls "gs://$GCS_BUCKET/backups/" --project="$GCP_PROJECT" | tail -1 | xargs basename)}"
src="gs://$GCS_BUCKET/backups/$ts"
net=salesbot-restorecheck
work=""
pw="$(head -c 18 /dev/urandom | od -An -tx1 | tr -d ' \n')"
fails=()
fail() { fails+=("$1"); echo "  FAIL $1"; }

cleanup() {
  docker rm -f $(docker ps -aq --filter label=salesbot.restorecheck) >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
  [ -n "$work" ] && rm -rf "$work"
}
trap cleanup EXIT
cleanup; work="$(mktemp -d /tmp/restorecheck.XXXXXX)"; chmod 700 "$work"

image() { docker inspect -f '{{.Config.Image}}' "$(docker compose ps -q "$1")"; }
live_env() { docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(docker compose ps -q "$1")" | grep . > "$work/$1.env"; }
run() {  # name, then docker run arguments
  local name="$1"; shift
  docker run -d --name "$name" --label salesbot.restorecheck=1 --network "$net" "$@" >/dev/null
}
wait_pg() {  # container, database: ready on TCP, i.e. after the init scripts and the restart that follows them
  for _ in $(seq 120); do
    docker exec "$1" pg_isready -q -h 127.0.0.1 -U postgres -d "$2" && return 0
    sleep 1
  done
  return 1
}
gs() { gcloud storage cat "$src/$1" --project="$GCP_PROJECT"; }

echo "restore check of $src"
gcloud storage ls "$src/" --project="$GCP_PROJECT" >/dev/null || { echo "no backup at $src"; exit 1; }
docker network create --internal "$net" >/dev/null

# ---------------------------------------------------------------- Postgres
pg_counts() {  # psql command prefix... : "schema.table|rows" for every table, sorted
  "$@" -At -v ON_ERROR_STOP=1 <<'SQL' | sort
SELECT format('SELECT %L || ''|'' || count(*) FROM %I.%I', n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_toast'
\gexec
SQL
}
compare() {  # label, live counts file, restored counts file
  awk -F'|' -v label="$1" '
    NR == FNR { live[$1] = $2; next }
    { got[$1] = $2 }
    END {
      for (t in live) { n++; if (!(t in got)) { missing++; if (missing <= 5) print "  FAIL " label ": table " t " missing" }
                        else if (got[t] == live[t]) same++; else { diff++; if (diff <= 8) print "  diff " t ": live " live[t] ", restored " got[t] } }
      for (t in got) rows += got[t]
      printf "  %s: %d tables, %d rows restored; %d identical to live, %d differ (written since the backup), %d missing\n", label, n, rows, same, diff, missing + 0
      exit missing > 0
    }' "$2" "$3"
}
restore_pg() {  # container, database, dump file, live service, pg_restore options
  local c="$1" db="$2" dump="$3" svc="$4"; shift 4
  gs "$dump" | docker exec -i "$c" pg_restore -U postgres -d "$db" --no-password "$@" 2> "$work/$db.err"
  local errors; errors="$(grep -c '^pg_restore: error' "$work/$db.err")"
  if ((errors)); then
    fail "$db: pg_restore reported $errors errors"
    grep '^pg_restore: error' "$work/$db.err" | cut -c1-200 | sort | uniq -c | sort -rn | head -5
  else
    echo "  $db: pg_restore without errors"
  fi
  pg_counts docker compose exec -T "$svc" psql -U postgres -d "$db" > "$work/$db.live"
  pg_counts docker exec -i "$c" psql -U postgres -d "$db" > "$work/$db.restored"
  compare "$db" "$work/$db.live" "$work/$db.restored" || fail "$db: tables missing"
}

echo "Postgres"
run rc-cw-pg --tmpfs /var/lib/postgresql/data -e POSTGRES_DB=chatwoot_production -e POSTGRES_PASSWORD="$pw" \
  "$(image cw-postgres)"
run rc-agents-pg --tmpfs /var/lib/postgresql/data -e POSTGRES_DB=fazerai_agents_db -e POSTGRES_PASSWORD="$pw" \
  "$(image agents-postgres)" postgres -c shared_preload_libraries=pg_stat_statements
run rc-platform-pg --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD="$pw" -e LANGFUSE_DB_PASSWORD="$pw" \
  -e TWENTY_DB_PASSWORD="$pw" -e HATCHET_DB_PASSWORD="$pw" \
  -v "$root/stack/platform/pg-init.sh:/docker-entrypoint-initdb.d/10-apps.sh:ro" "$(image platform-postgres)"
run rc-redis --tmpfs /data "$(image redis)"
for spec in "rc-cw-pg chatwoot_production" "rc-agents-pg fazerai_agents_db" "rc-platform-pg twenty"; do
  set -- $spec
  wait_pg "$1" "$2" || fail "$2: the empty server did not start"
done

restore_pg rc-cw-pg chatwoot_production chatwoot_production.dump cw-postgres
# agents: the runtime role (row-level security policies name it) is provisioned by the app on boot, before
# migrations; on an empty server it must exist before the restore, so the app's own provisioning runs first. It
# also creates the langgraph schema, which the dump brings again: --clean --if-exists replaces it.
live_env agents
agents_db="postgres://postgres:$pw@rc-agents-pg:5432/fazerai_agents_db"
agents_app="postgres://fazerai_app:$pw@rc-agents-pg:5432/fazerai_agents_db"
docker run --rm --label salesbot.restorecheck=1 --network "$net" --env-file "$work/agents.env" \
  -e MIGRATION_DATABASE_URL="$agents_db" -e DATABASE_URL="$agents_app" -e LANGGRAPH_DATABASE_URL="$agents_app" \
  "$(image agents)" bun scripts/db-bootstrap.ts > "$work/agents-bootstrap.log" 2>&1 \
  || { fail "agents: role provisioning on the empty server"; tail -5 "$work/agents-bootstrap.log"; }
restore_pg rc-agents-pg fazerai_agents_db fazerai_agents_db.dump agents-postgres --clean --if-exists
restore_pg rc-platform-pg twenty twenty.dump platform-postgres

# ---------------------------------------------------------------- SQLite
read -r -d '' COUNTS <<'PY'
import os, sqlite3, sys
for dirpath, _, files in os.walk(sys.argv[1]):
    for f in sorted(files):
        p = os.path.join(dirpath, f)
        with open(p, "rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                continue
        db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        name = os.path.relpath(p, sys.argv[1])
        if len(sys.argv) > 2:
            print(f"{name}|integrity|{db.execute('PRAGMA integrity_check').fetchone()[0]}")
        for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            n = db.execute('SELECT count(*) FROM "%s"' % t).fetchone()[0]
            print(f"{name}/{t}|{n}")
PY
echo "SQLite"
for svc in group-watcher voice tickets orchestrator tg-userbot; do
  mkdir -p "$work/sq/$svc"
  if ! { gs "$svc.tgz" > "$work/$svc.tgz" && tar -xzf "$work/$svc.tgz" -C "$work/sq/$svc"; }; then
    fail "$svc: archive unreadable"; continue
  fi
  # owners in the archive = owners of the live files (the services run as different users; a restore as root keeps them)
  tar -tvzf "$work/$svc.tgz" --numeric-owner | awk '{sub("/", ":", $2); print $2, $NF}' | sort > "$work/$svc.owners"
  docker compose exec -T "$svc" sh -c 'cd /data && find . -type f ! -name "*-wal" ! -name "*-shm" ! -name "*-journal" ! -name "*.session" \
    -exec stat -c "%u:%g %n" {} +' < /dev/null | sed 's| \./| |' | sort > "$work/$svc.live-owners"
  cmp -s "$work/$svc.owners" "$work/$svc.live-owners" \
    || fail "$svc: file owners in the archive differ from live: $(diff "$work/$svc.owners" "$work/$svc.live-owners" | grep '^[<>]' | head -3 | tr '\n' ' ')"
  python3 -I -c "$COUNTS" "$work/sq/$svc" integrity > "$work/$svc.all"
  bad="$(grep '|integrity|' "$work/$svc.all" | grep -v '|ok$')"
  [ -n "$bad" ] && fail "$svc: integrity_check: $bad"
  grep -v '|integrity|' "$work/$svc.all" | sort > "$work/$svc.restored"
  # the Telegram login (userbot.session of Telethon, kurigram.session) stays out of the backup on purpose
  docker compose exec -T "$svc" python3 -I -c "$COUNTS" /data < /dev/null | grep -v '^[a-z]*\.session/' | sort \
    > "$work/$svc.live"
  compare "$svc" "$work/$svc.live" "$work/$svc.restored" || fail "$svc: tables missing"
done
for s in userbot kurigram; do
  [ -e "$work/sq/tg-userbot/$s.session" ] && fail "tg-userbot: the Telegram login ($s.session) is in the backup"
done

# ---------------------------------------------------------------- files
echo "files"
mkdir -p "$work/cw-storage" "$work/twenty-storage"
gs chatwoot-storage.tgz | tar -xz -C "$work/cw-storage" || fail "chatwoot-storage: archive unreadable"
gs twenty-storage.tgz | tar -xz -C "$work/twenty-storage" || fail "twenty-storage: archive unreadable"
echo "  chatwoot-storage: $(find "$work/cw-storage" -type f | wc -l) files," \
     "live $(docker compose exec -T cw-rails find /app/storage -type f < /dev/null | wc -l)"
echo "  twenty-storage: $(find "$work/twenty-storage" -type f | wc -l) files," \
     "live $(docker compose exec -T twenty find /app/packages/twenty-server/.local-storage -type f < /dev/null | wc -l)"
chmod -R a+rX "$work/cw-storage" "$work/twenty-storage"

# ---------------------------------------------------------------- apps on the copy
echo "apps"
live_env cw-rails
docker run --rm --label salesbot.restorecheck=1 --network "$net" --env-file "$work/cw-rails.env" \
  -e POSTGRES_HOST=rc-cw-pg -e POSTGRES_PASSWORD="$pw" -e REDIS_URL=redis://rc-redis:6379 -e REDIS_PASSWORD= \
  -v "$work/cw-storage:/app/storage:ro" --entrypoint bundle "$(image cw-rails)" exec rails runner '
    pending = ActiveRecord::Base.connection_pool.migration_context.needs_migration?
    blobs = ActiveStorage::Blob.where(service_name: "local")
    lost = blobs.reject { |b| b.service.exist?(b.key) }.size
    puts "  chatwoot: #{Account.count} accounts, #{Inbox.count} inboxes, #{Contact.count} contacts, " \
         "#{Conversation.count} conversations, #{Message.count} messages; files #{blobs.count - lost}/#{blobs.count} present; " \
         "pending migrations: #{pending}"
    exit(pending || lost > 0 ? 1 : 0)' 2> "$work/cw-runner.err" | grep '^  ' \
  || { fail "chatwoot does not read the copy cleanly"; grep -v -i warn "$work/cw-runner.err" | tail -5; }

run rc-agents --env-file "$work/agents.env" -e MIGRATION_DATABASE_URL="$agents_db" -e DATABASE_URL="$agents_app" \
  -e LANGGRAPH_DATABASE_URL="$agents_app" "$(image agents)"
live_env twenty
run rc-twenty --env-file "$work/twenty.env" -e PG_DATABASE_URL="postgres://twenty:$pw@rc-platform-pg:5432/twenty" \
  -e REDIS_URL=redis://rc-redis:6379/1 -v "$work/twenty-storage:/app/packages/twenty-server/.local-storage" \
  "$(image twenty)"

ok=""
for _ in $(seq 60); do
  docker exec rc-agents wget -q -O /dev/null http://127.0.0.1:3000/api/health 2>/dev/null && { ok=1; break; }
  [ "$(docker inspect -f '{{.State.Running}}' rc-agents)" = true ] || break
  sleep 3
done
if [ -n "$ok" ]; then echo "  agents: boots on the copy, /api/health ok"
else fail "agents does not boot on the copy"; docker logs rc-agents 2>&1 | tail -8 | cut -c1-200; fi

ok=""
for _ in $(seq 100); do
  docker exec rc-twenty curl -fs http://127.0.0.1:3000/healthz >/dev/null 2>&1 && { ok=1; break; }
  [ "$(docker inspect -f '{{.State.Running}}' rc-twenty)" = true ] || break
  sleep 3
done
if [ -z "$ok" ]; then
  fail "twenty does not boot on the copy"; docker logs rc-twenty 2>&1 | tail -8 | cut -c1-200
else
  key="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(docker compose ps -q orchestrator)" \
         | sed -n 's/^TWENTY_API_KEY=//p')"
  for obj in people companies; do
    got="$(printf '%s\n' "$key" | docker exec -i rc-twenty sh -c 'read -r k; curl -fs -H "Authorization: Bearer $k" \
             "http://127.0.0.1:3000/rest/'"$obj"'?limit=1"' | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["totalCount"])' 2>/dev/null)"
    if [ -n "$got" ]; then echo "  twenty: API answers with the live key, $obj: $got"
    else fail "twenty: the API on the copy does not answer $obj with the live key"; fi
  done
fi

echo
if ((${#fails[@]})); then
  echo "RESTORE CHECK FAILED (${#fails[@]}):"; printf '  %s\n' "${fails[@]}"; exit 1
fi
echo "RESTORE CHECK OK: $ts"
