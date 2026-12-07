#!/usr/bin/env bash
# Start the shipctl API + dashboard together. Ctrl+C stops both.
# If either one crashes, the other is stopped too (no half-running setup).
#
# Usage:  ./scripts/start.sh            build the dashboard if needed, then start
#         ./scripts/start.sh --rebuild  force a fresh dashboard build first
# Ports:  SHIPCTL_API_PORT (default 8787), SHIPCTL_WEB_PORT (default 3000)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
API_PORT="${SHIPCTL_API_PORT:-8787}"
WEB_PORT="${SHIPCTL_WEB_PORT:-3000}"
API_PID=""; WEB_PID=""

say()  { printf '%s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; exit 1; }

stop() {
  trap - INT TERM EXIT
  [ -z "$API_PID$WEB_PID" ] && return 0   # nothing was started: nothing to stop
  say ""; say "Stopping…"
  for pid in "$WEB_PID" "$API_PID"; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  say "Stopped API and dashboard."
}
trap stop INT TERM EXIT

# `|| true`: lsof exits non-zero when the port is FREE, which `set -e` would treat as fatal.
port_owner() { { lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null || true; } | awk 'NR==2 {print $1 " (pid " $2 ")"}'; }

# ── Preflight ──────────────────────────────────────────────────────────────
cd "$ROOT"
[ -x .venv/bin/python ] || fail "Python env missing. Run: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
[ -d dashboard/node_modules ] || fail "Dashboard deps missing. Run: (cd dashboard && npm install)"
for p in "$API_PORT" "$WEB_PORT"; do
  owner="$(port_owner "$p")"
  [ -z "$owner" ] || fail "Port $p is already in use by $owner. Stop it first (or close that terminal)."
done

if [ "${1:-}" = "--rebuild" ] || [ ! -f dashboard/.next/BUILD_ID ]; then
  say "▶ Building dashboard (one-time, ~30s)…"
  (cd dashboard && NEXT_TELEMETRY_DISABLED=1 ./node_modules/.bin/next build >/dev/null) \
    || fail "Dashboard build failed. Run: (cd dashboard && npx next build) to see why."
fi

# ── Start ──────────────────────────────────────────────────────────────────
say "▶ Starting API on 127.0.0.1:$API_PORT"
SHIPCTL_API_PORT="$API_PORT" .venv/bin/python -m shipctl.api &
API_PID=$!
curl -s --retry 20 --retry-connrefused --retry-delay 1 -o /dev/null "http://127.0.0.1:$API_PORT/api/health" \
  || fail "API did not start (see errors above)."

say "▶ Starting dashboard on 127.0.0.1:$WEB_PORT"
# `exec` so WEB_PID is the server itself (npx would leave an orphan on Ctrl+C).
(cd dashboard && SHIPCTL_API_URL="http://127.0.0.1:$API_PORT" NEXT_TELEMETRY_DISABLED=1 \
  exec ./node_modules/.bin/next start --hostname 127.0.0.1 --port "$WEB_PORT" >/dev/null) &
WEB_PID=$!
curl -s --retry 30 --retry-connrefused --retry-delay 1 -o /dev/null "http://127.0.0.1:$WEB_PORT/" \
  || fail "Dashboard did not start."

accounts="$(.venv/bin/shipctl user list 2>/dev/null | awk '{print $1}' | paste -sd, - || true)"
say ""
say "✓ Ready:  http://127.0.0.1:$WEB_PORT"
say "  Accounts: ${accounts:-none yet. Create one: .venv/bin/shipctl user add <name>}"
say "  Press Ctrl+C to stop both."

# ── Supervise: if either process dies, stop the other ──────────────────────
while kill -0 "$API_PID" 2>/dev/null && kill -0 "$WEB_PID" 2>/dev/null; do
  sleep 2
done
kill -0 "$API_PID" 2>/dev/null || say "✗ The API stopped unexpectedly."
kill -0 "$WEB_PID" 2>/dev/null || say "✗ The dashboard stopped unexpectedly."
exit 1
