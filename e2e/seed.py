"""Seed an ISOLATED state DB for the browser E2E test (never the real one).

Scenario: a release halted at the canary (acme) after a flaky smoke failure, so the
test can re-verify acme for real and see "Resume release" offered.
The release version is whatever acme is ACTUALLY running: re-verify runs real smoke
tests against the live app, so a hardcoded version breaks as soon as the fleet moves on.
"""
import json, os, secrets, sys
from shipctl import auth, kube, state
from pathlib import Path
# Refuse to seed the real state DB: only an explicit, separate SHIPCTL_STATE_DB is allowed.
assert os.environ.get("SHIPCTL_STATE_DB") and Path(state.DB_PATH).name != "state.db", state.DB_PATH

live = kube.read_all()
V = live["acme"].app_version if "acme" in live else None
if not V:
    sys.exit("e2e seed: acme is not running in the cluster; deploy the silos first")
PREV = "v1" if V != "v1" else "v0"   # display only: the test never rolls back

creds = {u: secrets.token_urlsafe(12) for u in ("software-engineer", "alice")}
with state.connect() as db:
    for u, pw in creds.items():
        auth.add_user(db, u, pw)
    state.put(db, "acme", V, state.SiloState.FAILED, previous_version=PREV)
    state.put(db, "globex", V, state.SiloState.HEALTHY, previous_version=PREV)
    state.put(db, "initech", V, state.SiloState.HEALTHY, previous_version=PREV)
    rid = state.start_release(db, V)
    db.execute("UPDATE releases SET actor='alice' WHERE id=?", (rid,))
    state.audit(db, "release-start", None, f"#{rid} {V}", who="alice")
    state.audit(db, "deploy-start", "acme", f"{PREV} -> {V}", who="alice")
    state.record_smoke(db, "acme", V, "rollout", [
        {"check": "readiness", "pass": True, "ms": 41, "attempts": 1, "detail": "HTTP 200"},
        {"check": "version_and_tenant", "pass": True, "ms": 5, "attempts": 1, "detail": ""},
        {"check": "create_order", "pass": False, "ms": 6038, "attempts": 3, "detail": "URLError: timed out"},
    ], release_id=rid)
    state.audit(db, "smoke-fail", "acme", "failed: create_order", who="alice")
    state.set_release(db, rid, "HALTED", "acme failed")
    state.audit(db, "release-halt", "acme", f"#{rid} halted; untouched: globex, initech", who="alice")
json.dump(creds, open(sys.argv[1], "w"))
print(f"seeded {state.DB_PATH} (scenario version {V}, live on acme)")
