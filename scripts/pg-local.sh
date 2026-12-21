#!/usr/bin/env bash
# Project-local PostgreSQL cluster (no system service, no TCP listener).
# Data lives in data/pg/data, the socket in data/pg/run. Uses the Homebrew postgresql@17 binaries.
#
#   scripts/pg-local.sh init     # create cluster + "atlas" database (idempotent)
#   scripts/pg-local.sh start|stop|status|url|psql
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PGROOT="$ROOT/data/pg"
PGDATA="$PGROOT/data"
PGRUN="$PGROOT/run"
PGPORT="${ATLAS_PG_PORT:-5433}"   # only names the socket file (.s.PGSQL.5433); nothing listens on TCP
PGUSER_NAME="atlas"
PGDB="atlas"

find_bin() {
  local name="$1"
  for dir in /opt/homebrew/opt/postgresql@17/bin /usr/local/opt/postgresql@17/bin /opt/homebrew/bin /usr/local/bin; do
    [[ -x "$dir/$name" ]] && { echo "$dir/$name"; return 0; }
  done
  command -v "$name" 2>/dev/null || { echo "error: $name not found (brew install postgresql@17)" >&2; return 1; }
}

PG_CTL="$(find_bin pg_ctl)"
INITDB="$(find_bin initdb)"
PSQL="$(find_bin psql)"
CREATEDB="$(find_bin createdb)"

url() {
  echo "postgresql+psycopg://${PGUSER_NAME}@/${PGDB}?host=${PGRUN}&port=${PGPORT}"
}

is_running() { "$PG_CTL" -D "$PGDATA" status >/dev/null 2>&1; }

cmd_init() {
  mkdir -p "$PGROOT" "$PGRUN"
  chmod 700 "$PGROOT"
  if [[ ! -f "$PGDATA/PG_VERSION" ]]; then
    echo "→ initialising PostgreSQL cluster in $PGDATA"
    "$INITDB" -D "$PGDATA" -U "$PGUSER_NAME" --auth=trust --encoding=UTF8 --locale=C >/dev/null
    # Unix socket only, inside the project; peer access is limited by directory permissions (700).
    cat >>"$PGDATA/postgresql.conf" <<EOF

# --- Atlas Apply local cluster ---
listen_addresses = ''
port = ${PGPORT}
unix_socket_directories = '${PGRUN}'
unix_socket_permissions = 0700
max_connections = 60
shared_buffers = 128MB
log_destination = 'stderr'
logging_collector = on
log_directory = 'log'
log_min_duration_statement = 2000
EOF
  fi
  cmd_start
  if ! "$PSQL" -h "$PGRUN" -p "$PGPORT" -U "$PGUSER_NAME" -d postgres -tAc "select 1 from pg_database where datname='${PGDB}'" | grep -q 1; then
    "$CREATEDB" -h "$PGRUN" -p "$PGPORT" -U "$PGUSER_NAME" "$PGDB"
    echo "→ created database ${PGDB}"
  fi
  echo "DATABASE_URL=$(url)"
}

cmd_start() {
  [[ -f "$PGDATA/PG_VERSION" ]] || { echo "cluster not initialised; run: $0 init" >&2; exit 1; }
  if is_running; then echo "postgres already running"; return 0; fi
  mkdir -p "$PGRUN"
  "$PG_CTL" -D "$PGDATA" -l "$PGROOT/server.log" -w -t 30 start >/dev/null
  echo "postgres started (socket $PGRUN, port-tag $PGPORT)"
}

cmd_stop() {
  if is_running; then "$PG_CTL" -D "$PGDATA" -m fast -w stop >/dev/null; echo "postgres stopped"; else echo "postgres not running"; fi
}

case "${1:-status}" in
  init) cmd_init ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) if is_running; then echo "running"; else echo "stopped"; exit 3; fi ;;
  url) url ;;
  psql) shift; exec "$PSQL" -h "$PGRUN" -p "$PGPORT" -U "$PGUSER_NAME" "$PGDB" "$@" ;;
  *) echo "usage: $0 {init|start|stop|status|url|psql}" >&2; exit 2 ;;
esac
