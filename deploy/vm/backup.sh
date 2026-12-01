#!/usr/bin/env bash
# Nightly backup to gs://$GCS_BUCKET/backups/<UTC time>/ (the bucket deletes it after 30 days). Runs on the VM
# (systemd timer salesbot-backup), streams straight to the bucket, nothing on local disk:
#   <db>.dump        pg_dump -Fc of Chatwoot, agents and Twenty (the cards operators also edit by hand)
#   <service>.tgz    the SQLite state of the stack's own services (deploy/vm/snapshot.py: consistent copies):
#                    group-watcher (needs, offers, opt-outs, funnel), voice (calls, leads, campaigns), tickets,
#                    orchestrator (events already applied to the cards), tg-userbot (chat map, without the login)
#   <files>.tgz      Chatwoot attachments (voice notes, photos) and Twenty's files
# Not backed up, on purpose: the WhatsApp and Telegram sessions (secrets: a new QR or login instead), Langfuse traces,
# Hatchet runs, Redis queues. One part failing does not stop the others; the exit code says that something failed.
# Restore and its check: deploy/vm/restore-check.sh.
set -uo pipefail
root=/srv/salesbot
source "$root/deploy/gcp.env"
cd "$root/stack"
ts="$(date -u +%Y%m%dT%H%M%SZ)"
dest="gs://$GCS_BUCKET/backups/$ts"
failed=()

put() {  # name, then the command whose stdout is the object
  local name="$1"; shift
  "$@" < /dev/null | gcloud storage cp - "$dest/$name" --project="$GCP_PROJECT" --quiet || failed+=("$name")
}
snapshot() {  # service, then snapshot.py arguments
  local svc="$1"; shift
  docker compose exec -T "$svc" python3 -I -c "$(cat "$root/deploy/vm/snapshot.py")" "$@"
}

for spec in "cw-postgres chatwoot_production" "agents-postgres fazerai_agents_db" "platform-postgres twenty"; do
  set -- $spec
  put "$2.dump" docker compose exec -T "$1" pg_dump -U postgres -Fc "$2"
done
put group-watcher.tgz snapshot group-watcher /data
put voice.tgz snapshot voice /data
put tickets.tgz snapshot tickets /data
put orchestrator.tgz snapshot orchestrator /data
put tg-userbot.tgz snapshot tg-userbot /data --skip userbot.session --skip kurigram.session
put chatwoot-storage.tgz docker compose exec -T cw-rails tar -C /app/storage -czf - .
put twenty-storage.tgz docker compose exec -T twenty tar -C /app/packages/twenty-server/.local-storage -czf - .

if ((${#failed[@]})); then
  echo "backup $ts -> $dest/ FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "backup $ts -> $dest/"
