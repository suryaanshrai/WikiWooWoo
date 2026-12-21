#!/usr/bin/env bash
# Restore a backup into an ephemeral pgvector container and verify. Usage: wk-restore-drill.sh FILE.dump.age AGE_IDENTITY_FILE
set -euo pipefail
FILE="${1:?backup file}"; ID="${2:?age identity file}"
NAME=wk-restore-drill; PW=drill
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -e POSTGRES_PASSWORD=$PW -p 127.0.0.1:55432:5432 pgvector/pgvector:pg16 >/dev/null
trap 'docker rm -f "$NAME" >/dev/null' EXIT
for _ in $(seq 30); do docker exec "$NAME" pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1; done
docker exec "$NAME" psql -U postgres -c 'CREATE DATABASE wikiwoowoo' >/dev/null
docker exec "$NAME" psql -U postgres -d wikiwoowoo -c 'CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS citext;' >/dev/null
age -d -i "$ID" "$FILE" | docker exec -i "$NAME" pg_restore -U postgres -d wikiwoowoo --no-owner --exit-on-error
docker exec "$NAME" psql -U postgres -d wikiwoowoo -tAc \
  "SELECT 'alembic='||version_num FROM alembic_version; SELECT 'users='||count(*) FROM users; SELECT 'runs='||count(*) FROM runs;"
echo "restore drill ok (then run: wikiwoowoo migrate against the restored DB to recreate checkpoint tables)"
