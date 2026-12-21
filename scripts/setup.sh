#!/usr/bin/env bash
# One-time (idempotent) local setup for macOS / Linux.
#   scripts/setup.sh            # SQLite (zero-config)
#   scripts/setup.sh --postgres # project-local PostgreSQL cluster (recommended for daily use)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
USE_PG=0
[[ "${1:-}" == "--postgres" ]] && USE_PG=1

say() { printf '\033[1m→ %s\033[0m\n' "$*"; }

# --- python ------------------------------------------------------------------------------------------
PY="${PYTHON:-}"
if [[ -z "$PY" ]]; then
  for c in python3.14 python3.13 python3.12 python3; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)'; then PY="$c"; break; fi
  done
fi
[[ -n "$PY" ]] || { echo "Python >= 3.12 is required (brew install python@3.13)"; exit 1; }

if [[ ! -x backend/.venv/bin/python ]]; then
  say "creating virtualenv with $PY"
  "$PY" -m venv backend/.venv
fi
say "installing backend dependencies"
backend/.venv/bin/python -m pip install -q --upgrade pip
backend/.venv/bin/python -m pip install -q -e "backend[dev]"

say "installing Chromium for Playwright (form automation + PDF rendering)"
backend/.venv/bin/python -m playwright install chromium >/dev/null

# --- frontend ----------------------------------------------------------------------------------------
if command -v pnpm >/dev/null; then PKG=pnpm; else PKG=npm; fi
say "installing frontend dependencies ($PKG)"
(cd frontend && $PKG install --silent >/dev/null 2>&1 || $PKG install)

# --- data dirs ---------------------------------------------------------------------------------------
mkdir -p data/{candidate,documents,backups,browser,logs,artifacts}
chmod 700 data

# --- .env with generated secrets ---------------------------------------------------------------------
if [[ ! -f .env ]]; then
  say "creating .env with freshly generated secrets"
  cp .env.example .env
  SECRET=$(backend/.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')
  FKEY=$(backend/.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
  STOKEN=$(backend/.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(18))')
  # Adopt a key the app already generated (data/.secret_key) so existing sessions/data stay valid.
  [[ -s data/.secret_key ]] && SECRET=$(cat data/.secret_key)
  backend/.venv/bin/python - "$SECRET" "$FKEY" "$STOKEN" <<'EOF'
import re, sys, pathlib
p = pathlib.Path(".env"); s = p.read_text()
for k, v in zip(("SECRET_KEY", "ENCRYPTION_KEY", "SETUP_TOKEN"), sys.argv[1:]):
    s = re.sub(rf"^{k}=.*$", f"{k}={v}", s, flags=re.M)
p.write_text(s)
EOF
  chmod 600 .env
  echo "   SETUP_TOKEN (needed once to create your account): $(grep '^SETUP_TOKEN=' .env | cut -d= -f2)"
  echo "   ENCRYPTION_KEY is in .env — back it up (password manager). Without it, stored credentials can't be decrypted."
else
  say ".env exists — leaving it untouched"
fi

# --- database ----------------------------------------------------------------------------------------
if [[ $USE_PG -eq 1 ]]; then
  say "initialising project-local PostgreSQL"
  scripts/pg-local.sh init >/dev/null
  URL=$(scripts/pg-local.sh url)
  backend/.venv/bin/python - "$URL" <<'EOF'
import re, sys, pathlib
p = pathlib.Path(".env"); s = p.read_text()
s = re.sub(r"^DATABASE_URL=.*$", f"DATABASE_URL={sys.argv[1]}", s, flags=re.M)
p.write_text(s)
EOF
  echo "   DATABASE_URL set to the local cluster"
fi

say "applying database migrations"
(cd backend && .venv/bin/alembic upgrade head)

say "building the dashboard"
(cd frontend && $PKG run build >/dev/null) && echo "   frontend/dist ready" || echo "   (frontend build failed — run 'make frontend' to see errors)"

cat <<EOF

Done. Next:
  make dev        # API :8000 + worker + Vite dev server :5173  (or: make run → single URL http://localhost:8000)
  open http://localhost:5173  and create your account (SETUP_TOKEN is in .env)
  Connect Claude:  claude auth login   # sign in with your Claude subscription (Atlas Apply never uses paid API keys)
EOF
