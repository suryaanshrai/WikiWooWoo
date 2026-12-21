#!/usr/bin/env bash
# Host safety net, cron every 15 min: disk (>80% warn, >90% crit), low memory, unhealthy containers.
# Config: /etc/wikiwoowoo/host-check.env (OPS_WEBHOOK_URL, optional WK_COMPOSE_DIR)
set -uo pipefail
[ -f /etc/wikiwoowoo/host-check.env ] && . /etc/wikiwoowoo/host-check.env
HOST="$(hostname)"
alert() { # severity name message
  echo "[$1] $2: $3" >&2
  [ -n "${OPS_WEBHOOK_URL:-}" ] && curl -fsS -m 10 -H 'Content-Type: application/json' \
    -d "{\"alert\":\"$2\",\"summary\":\"$3 (host $HOST, $1)\",\"details\":{}}" "$OPS_WEBHOOK_URL" >/dev/null
  return 0
}
for mp in / /var/lib/docker; do
  [ -d "$mp" ] || continue
  pct="$(df --output=pcent "$mp" | tail -1 | tr -dc 0-9)"
  if [ "$pct" -ge 90 ]; then alert critical DiskSpaceLow "$mp at ${pct}%"
  elif [ "$pct" -ge 80 ]; then alert warn DiskSpaceLow "$mp at ${pct}%"; fi
done
avail_mb="$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)"
[ "$avail_mb" -lt 500 ] && alert warn HostMemoryLow "only ${avail_mb} MB available"
if [ -n "${WK_COMPOSE_DIR:-}" ] && command -v docker >/dev/null; then
  bad="$(cd "$WK_COMPOSE_DIR" && docker compose ps --format '{{.Service}} {{.Health}}' | grep -c unhealthy)"
  [ "$bad" -gt 0 ] && alert critical ServiceDown "$bad unhealthy container(s)"
fi
exit 0
