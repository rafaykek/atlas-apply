#!/usr/bin/env bash
# Development: API (auto-reload) on :8000, worker, and the Vite dev server on :5173.
# Ctrl-C stops everything. Use `make run` instead for a single-URL production-style run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
[[ -x backend/.venv/bin/python ]] || { echo "Run scripts/setup.sh first."; exit 1; }

if [[ -f .env ]] && grep -q '^DATABASE_URL=.*data/pg/run' .env; then
  scripts/pg-local.sh start
fi

echo "→ migrating database"
(cd backend && .venv/bin/alembic upgrade head)

PIDS=()
cleanup() {
  trap - INT TERM EXIT
  echo; echo "→ stopping"
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

(cd backend && exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app) &
PIDS+=($!)
(cd backend && exec .venv/bin/python -m app.worker) &
PIDS+=($!)
if command -v pnpm >/dev/null; then PKG=pnpm; else PKG=npm; fi
(cd frontend && exec $PKG run dev -- --host 127.0.0.1 --port 5173 --strictPort) &
PIDS+=($!)

echo "→ dashboard http://localhost:5173   API http://localhost:8000/api/docs"
# bash 3.2 (macOS default) has no `wait -n`: poll until any child exits, then clean up the rest.
while :; do
  for pid in "${PIDS[@]}"; do
    kill -0 "$pid" 2>/dev/null || { echo "→ process $pid exited"; exit 1; }
  done
  sleep 2
done
