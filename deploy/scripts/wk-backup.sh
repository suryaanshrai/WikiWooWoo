#!/usr/bin/env bash
# Daily encrypted logical backup of the app DB without data that can be rebuilt. Cron 04:00 UTC as root.
# Config: /etc/wikiwoowoo/backup.env  (WK_BACKUP_DB_URL, WK_BACKUP_DIR, WK_AGE_RECIPIENT,
#   optional RESTIC_REPOSITORY + RESTIC_PASSWORD_FILE, BACKUP_HEARTBEAT_URL, WK_BACKUP_KEEP_DAYS)
set -euo pipefail
[ -f /etc/wikiwoowoo/backup.env ] && . /etc/wikiwoowoo/backup.env
: "${WK_BACKUP_DB_URL:?set WK_BACKUP_DB_URL}" "${WK_AGE_RECIPIENT:?set age public key}"
DIR="${WK_BACKUP_DIR:-/var/backups/wikiwoowoo}"
KEEP="${WK_BACKUP_KEEP_DAYS:-14}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DIR"; umask 077
OUT="$DIR/wk-$TS.dump.age"

pg_dump --format=custom --compress=6 --no-owner --no-privileges --dbname="$WK_BACKUP_DB_URL" \
  --exclude-table-data='public.articles' --exclude-table-data='public.article_sources' \
  --exclude-table-data='public.sections' --exclude-table-data='public.chunks' \
  --exclude-table-data='public.checkpoints' --exclude-table-data='public.checkpoint_blobs' \
  --exclude-table-data='public.checkpoint_writes' --exclude-table-data='public.rate_counters' \
  --exclude-table-data='public.worker_heartbeats' \
  | age -r "$WK_AGE_RECIPIENT" -o "$OUT.partial"
mv "$OUT.partial" "$OUT"
[ -s "$OUT" ] || { echo "empty backup" >&2; exit 1; }

if [ -n "${RESTIC_REPOSITORY:-}" ]; then
  restic backup "$OUT" --tag wikiwoowoo
  restic forget --prune --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --tag wikiwoowoo
  [ "$(date -u +%u)" = 7 ] && restic check --read-data-subset=5%
fi
find "$DIR" -name 'wk-*.dump.age' -mtime +"$KEEP" -delete
[ -n "${BACKUP_HEARTBEAT_URL:-}" ] && curl -fsS -m 10 "$BACKUP_HEARTBEAT_URL" >/dev/null
echo "backup ok: $OUT"
