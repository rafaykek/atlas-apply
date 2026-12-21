#!/usr/bin/env bash
# Run Atlas Apply as macOS background services (start at login, restart on crash) — so discovery, follow-ups and
# notifications keep working with the terminal closed.
#   scripts/launchd.sh install | uninstall | status | logs
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
LABEL_API="com.atlas.api"
LABEL_WORKER="com.atlas.worker"
LABEL_PG="com.atlas.postgres"
LOGS="$ROOT/data/logs"
UID_NUM="$(id -u)"

plist() {  # label, program args (xml), workdir
  cat <<EOF2
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$1</string>
  <key>ProgramArguments</key><array>$2</array>
  <key>WorkingDirectory</key><string>$3</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGS/$1.out.log</string>
  <key>StandardErrorPath</key><string>$LOGS/$1.err.log</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
</dict></plist>
EOF2
}

arg() { printf '<string>%s</string>' "$@"; }

install() {
  [[ -x "$ROOT/backend/.venv/bin/python" ]] || { echo "Run scripts/setup.sh first."; exit 1; }
  [[ -f "$ROOT/frontend/dist/index.html" ]] || { echo "Build the dashboard first: make frontend"; exit 1; }
  mkdir -p "$AGENTS" "$LOGS"
  if grep -q '^DATABASE_URL=.*data/pg/run' "$ROOT/.env" 2>/dev/null; then
    PGBIN="$(dirname "$(command -v pg_ctl || echo /opt/homebrew/bin/pg_ctl)")"
    plist "$LABEL_PG" "$(arg "$PGBIN/postgres" -D "$ROOT/data/pg/data")" "$ROOT" >"$AGENTS/$LABEL_PG.plist"
    "$ROOT/scripts/pg-local.sh" stop >/dev/null || true   # hand the cluster over to launchd
    launchctl bootstrap "gui/$UID_NUM" "$AGENTS/$LABEL_PG.plist" 2>/dev/null || true
    sleep 2
  fi
  (cd "$ROOT/backend" && .venv/bin/alembic upgrade head)
  plist "$LABEL_API" "$(arg "$ROOT/backend/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port 8000)" "$ROOT/backend" >"$AGENTS/$LABEL_API.plist"
  plist "$LABEL_WORKER" "$(arg "$ROOT/backend/.venv/bin/python" -m app.worker)" "$ROOT/backend" >"$AGENTS/$LABEL_WORKER.plist"
  for l in "$LABEL_API" "$LABEL_WORKER"; do
    launchctl bootout "gui/$UID_NUM/$l" 2>/dev/null || true
    launchctl bootstrap "gui/$UID_NUM" "$AGENTS/$l.plist"
  done
  echo "Atlas Apply is running in the background → http://localhost:8000  (logs: $LOGS)"
}

uninstall() {
  for l in "$LABEL_API" "$LABEL_WORKER" "$LABEL_PG"; do
    launchctl bootout "gui/$UID_NUM/$l" 2>/dev/null || true
    rm -f "$AGENTS/$l.plist"
  done
  echo "Background services removed."
}

case "${1:-status}" in
  install) install ;;
  uninstall) uninstall ;;
  status) launchctl list | grep -E 'com\.atlas\.' || echo "not installed" ;;
  logs) tail -n 50 -f "$LOGS"/com.atlas.*.log ;;
  *) echo "usage: $0 {install|uninstall|status|logs}"; exit 2 ;;
esac
