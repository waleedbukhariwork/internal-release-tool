#!/usr/bin/env bash
# Browser E2E: isolated state DB + real API + real dashboard + headless Chrome.
# Touches the real cluster only through `shipctl verify acme` (smoke tests, read-mostly).
# Prereqs: dashboard built (cd dashboard && npm run build), Chrome installed, ports 3000/8787 free.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
export SHIPCTL_STATE_DB="$WORK/e2e.db"
cleanup() { kill "${API_PID:-}" "${WEB_PID:-}" 2>/dev/null || true; rm -rf "$WORK/e2e-profile"; }
trap cleanup EXIT
cd "$ROOT"
.venv/bin/python e2e/seed.py "$WORK/e2e_creds.json"
.venv/bin/python -m shipctl.api & API_PID=$!
# `exec` (not npx) so WEB_PID is the server itself; otherwise cleanup kills only a wrapper
# and an orphaned next-server keeps port 3000 and the output pipe open.
(cd dashboard && NEXT_TELEMETRY_DISABLED=1 exec ./node_modules/.bin/next start --hostname 127.0.0.1 --port 3000) & WEB_PID=$!
curl -s --retry 30 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:8787/api/health
curl -s --retry 30 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:3000/
node e2e/browser.mjs "$WORK"
echo "Screenshots: $WORK"
