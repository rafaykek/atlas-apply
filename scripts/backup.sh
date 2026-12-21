#!/usr/bin/env bash
# Backup: database dump + candidate files + generated documents → data/backups/atlas-<timestamp>.tar.gz (mode 600).
# Keeps the newest $KEEP archives (default 14). Secrets (.env, ENCRYPTION_KEY) are NOT included on purpose —
# store the encryption key in a password manager; without it, encrypted credentials/profile can't be read.
#
#   scripts/backup.sh               # local (SQLite or project-local PostgreSQL)
#   scripts/backup.sh --docker      # docker compose deployment
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
KEEP="${KEEP:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_DIR="$ROOT/data/backups"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT_DIR"
umask 077

DB_URL=""
[[ -f .env ]] && DB_URL="$(grep -E '^DATABASE_URL=' .env | cut -d= -f2- || true)"

if [[ "${1:-}" == "--docker" ]]; then
  docker compose exec -T postgres pg_dump -U atlas -d atlas --format=custom >"$WORK/atlas.pgdump"
  echo "→ dumped postgres (docker)"
elif [[ "$DB_URL" == postgresql* ]]; then
  PGRUN="$ROOT/data/pg/run"
  PG_DUMP="$(command -v pg_dump || echo /opt/homebrew/opt/postgresql@17/bin/pg_dump)"
  if [[ "$DB_URL" == *"$PGRUN"* ]]; then
    scripts/pg-local.sh start >/dev/null
    "$PG_DUMP" -h "$PGRUN" -p "${ATLAS_PG_PORT:-5433}" -U atlas -d atlas --format=custom >"$WORK/atlas.pgdump"
  else
    "$PG_DUMP" "$(echo "$DB_URL" | sed 's#postgresql+psycopg://#postgresql://#')" --format=custom >"$WORK/atlas.pgdump"
  fi
  echo "→ dumped postgres"
else
  # Online-consistent SQLite copy via the backup API (safe while the app is running).
  backend/.venv/bin/python - "$ROOT/data/atlas.db" "$WORK/atlas.db" <<'EOF'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
EOF
  echo "→ copied sqlite database"
fi

tar -czf "$OUT_DIR/atlas-$STAMP.tar.gz" -C "$WORK" . -C "$ROOT/data" candidate documents
chmod 600 "$OUT_DIR/atlas-$STAMP.tar.gz"
echo "→ $OUT_DIR/atlas-$STAMP.tar.gz ($(du -h "$OUT_DIR/atlas-$STAMP.tar.gz" | cut -f1))"

ls -1t "$OUT_DIR"/atlas-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f
