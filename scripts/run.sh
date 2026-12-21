#!/usr/bin/env bash
# Production-style local run: built dashboard served by the API on one URL (http://localhost:8000) + worker.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
[[ -x backend/.venv/bin/python ]] || { echo "Run scripts/setup.sh first."; exit 1; }
[[ -f frontend/dist/index.html ]] || { echo "→ building dashboard"; (cd frontend && (pnpm run build || npm run build)); }

if [[ -f .env ]] && grep -q '^DATABASE_URL=.*data/pg/run' .env; then
  scripts/pg-local.sh start
fi
(cd backend && .venv/bin/alembic upgrade head)

PIDS=()
cleanup() { trap - INT TERM EXIT; for pid in ${PIDS[@]+"${PIDS[@]}"}; do kill "$pid" 2>/dev/null || true; done; wait 2>/dev/null || true; }
trap cleanup INT TERM EXIT

(cd backend && exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --proxy-headers) &
PIDS+=($!)
(cd backend && exec .venv/bin/python -m app.worker) &
PIDS+=($!)
echo "→ Atlas Apply on http://localhost:8000"
# bash 3.2 (macOS default) has no `wait -n`: poll until any child exits, then clean up the rest.
while :; do
  for pid in "${PIDS[@]}"; do
    kill -0 "$pid" 2>/dev/null || { echo "→ process $pid exited"; exit 1; }
  done
  sleep 2
done
