#!/usr/bin/env bash
# Runs on the server, from /opt/shops. deploy/send.sh calls it.
#   on-server.sh start SHOP HOST     build, start, and wait until the shop answers
#   on-server.sh stop SHOP
#   on-server.sh snapshot SHOP       a fresh copy of the shop's data, as a .tar.gz on standard output
set -euo pipefail
cd "$(dirname "$0")/.."
do="${1:?}"; shop="${2:?}"
[[ "$shop" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "Bad shop name"; exit 1; }
export CLIENT="$shop" SHOP_HOST="${3:-unused.invalid}"
compose() { docker compose -f deploy/compose.yaml "$@"; }

case "$do" in
start)
  [[ "$SHOP_HOST" =~ ^[a-z0-9.-]+$ && -n "${3:-}" ]] || { echo "Bad host name"; exit 1; }
  sudo install -d -o 10001 -m 700 "/opt/shop-data/$shop"
  sudo chown -R 10001 "/opt/shop-data/$shop"; sudo chown 10001 "clients/$shop/.env"; sudo chmod 600 "clients/$shop/.env"
  printf '%s {\n\timport shop shop-%s\n}\n' "$SHOP_HOST" "$shop" > "sites/$shop.caddy"
  compose build -q
  compose up -d --force-recreate  # a new .env is not seen by a container that keeps running
  docker compose -f deploy/proxy/compose.yaml up -d
  docker compose -f deploy/proxy/compose.yaml exec -T caddy caddy reload --config /etc/caddy/Caddyfile 2>/dev/null || docker compose -f deploy/proxy/compose.yaml restart caddy
  for _ in $(seq 60); do
    if compose exec -T shop python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)" 2>/dev/null; then
      echo "The shop is running."; docker image prune -f >/dev/null; exit 0; fi
    sleep 2
  done
  echo "The shop did not start:"; compose logs --tail 30 shop; exit 1;;
stop) compose down;;
snapshot)
  compose exec -T shop python - <<'PY'
import sqlite3, contextlib
with contextlib.closing(sqlite3.connect("/data/shop.sqlite3")) as a, contextlib.closing(sqlite3.connect("/data/snapshot.sqlite3")) as b:
    a.backup(b)
    b.execute("PRAGMA journal_mode=DELETE")
PY
  sudo tar -C "/opt/shop-data/$shop" --transform 's/^snapshot\.sqlite3$/shop.sqlite3/' -czf - snapshot.sqlite3 uploads
  sudo rm "/opt/shop-data/$shop/snapshot.sqlite3";;
*) echo "start, stop or snapshot"; exit 1;;
esac
