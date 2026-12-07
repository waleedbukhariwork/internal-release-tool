"""HTTP API for the dashboard.

- Reads (GET overview/releases/silos/plan): no sign-in needed; SQLite opened mode=ro.
- Actions (POST /api/actions/*): require a signed-in user (shipctl.auth), are authorized
  against the RBAC policy (incl. separation of duties), and run the whitelisted shipctl
  CLI command as a background job, so RBAC, locking and auditing are enforced exactly
  as in a terminal (the CLI re-checks permissions for the passed-in user).
- Same logic as the CLI and the MCP server (shared planner/diagnostics modules).
- Honest degradation: if the cluster is unreachable, data from the state store is
  still served, but marked as not live (observed health = UNKNOWN).
- Binds to 127.0.0.1 only (see `main`). Only the dashboard server should call it.

Run: .venv/bin/python -m shipctl.api     (OpenAPI docs at /docs)
"""
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from . import auth, diagnostics, jobs, kube, planner, policy, state
from .inventory import load_inventory


@asynccontextmanager
async def lifespan(_app):
    if state.DB_PATH.exists():
        with state.connect() as db:
            jobs.mark_interrupted(db)   # a restarted API can't still be running old jobs
    yield


app = FastAPI(title="shipctl API", version="0.2.0", lifespan=lifespan,
              description="Release status across silos, and authenticated release actions.")


@contextmanager
def _db():
    if not state.DB_PATH.exists():
        raise HTTPException(503, "no shipctl state yet: run `shipctl status` once")
    with state.connect(readonly=True) as conn:
        yield conn


def _smoke_rows(db, where: str, args: tuple) -> list[dict]:
    """smoke_results was added in a later version. A read-only connection can't create
    it, so a state DB written by an older shipctl simply has no per-check history yet."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='smoke_results'").fetchone():
        return []
    return [dict(r) for r in db.execute(f"SELECT * FROM smoke_results WHERE {where}", args)]


def _live() -> tuple[dict, dict]:
    try:
        return kube.read_all(), {"ok": True, "error": None}
    except kube.KubeError as e:
        return {}, {"ok": False, "error": str(e)[:300]}


def _silo_rows(db, silos, live, cluster) -> list[dict]:
    rows = planner.snapshot(db, silos, live)
    if not cluster["ok"]:
        for r in rows:   # we don't know what's running: say so, don't guess
            r.update(observed_health="UNKNOWN", live_version=None, drift=False)
    return rows


def _next_action(db, rel) -> dict | None:
    """What a human must do next for the open release, and the exact command."""
    if not rel:
        return None
    v, rid, status = rel["version"], rel["id"], rel["status"]
    base = {"release_id": rid, "version": v, "started_by": rel["actor"]}
    if status == "AWAITING_APPROVAL":
        return {**base, "kind": "approval",
                "title": f"Release #{rid} {v} is waiting for approval",
                "detail": "The canary passed its smoke tests. An approver who did not start "
                          "this release must promote it to the remaining waves.",
                "command": f"shipctl rollout {v} --approve"}
    if status == "HALTED":
        failed = [r["silo"] for r in db.execute(
            "SELECT silo FROM silo_state WHERE state='FAILED' ORDER BY silo")]
        busy = [r["silo"] for r in db.execute(
            "SELECT silo FROM silo_state WHERE state IN ('DEPLOYING','VERIFYING','ROLLING_BACK') "
            "ORDER BY silo")]
        if busy:   # a verify/rollback is in progress: offering Resume now would be wrong
            return {**base, "kind": "busy", "failed_silos": failed,
                    "title": f"Release #{rid} {v} is halted: {', '.join(busy)} in progress",
                    "detail": "A re-verification or rollback is running. Wait for it to finish; "
                              "the next step will appear here.",
                    "command": None, "alternatives": []}
        if not failed:   # every failed silo was re-verified: the next step is to resume
            return {**base, "kind": "halted", "failed_silos": [],
                    "title": f"Release #{rid} {v} is halted, ready to resume",
                    "detail": "The silos that failed have since passed re-verification. "
                              "Resuming continues with the silos not yet on this version.",
                    "command": f"shipctl rollout {v}", "alternatives": []}
        return {**base, "kind": "halted",
                "title": f"Release #{rid} {v} halted: {', '.join(failed) or 'see audit log'} failed",
                "detail": "Other silos were not touched. Investigate the failed checks, then "
                          "roll back (or re-verify if the failure was a flaky check).",
                "command": "shipctl rollback",
                "failed_silos": failed,
                "alternatives": [f"shipctl verify {s}" for s in failed]}
    if status == "PAUSED":
        return {**base, "kind": "paused",
                "title": f"Release #{rid} {v} is paused",
                "detail": "Paused by an operator before the next silo.",
                "command": f"shipctl rollout {v}"}
    if status == "RUNNING":
        return {**base, "kind": "running",
                "title": f"Release #{rid} {v} is rolling out",
                "detail": "No action needed. Watch the silo states.", "command": None}
    return None


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/overview")
def overview():
    silos = load_inventory()
    live, cluster = _live()
    with _db() as db:
        rows = _silo_rows(db, silos, live, cluster)
        releases = [dict(r) for r in db.execute(
            "SELECT * FROM releases ORDER BY id DESC LIMIT 10")]
        audit = [dict(r) for r in state.recent_audit(db, 15)]
        action = _next_action(db, state.open_release(db))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cluster": cluster,
        "silos": rows,
        "unmanaged_namespaces": sorted(set(live) - {s.name for s in silos}),
        "releases": releases,
        "audit": audit,
        "action_needed": action,
    }


@app.get("/api/releases/{release_id}")
def release_detail(release_id: int):
    silos = load_inventory()
    with _db() as db:
        rel = db.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
        if not rel:
            raise HTTPException(404, f"release #{release_id} not found")
        nxt = db.execute("SELECT started_at FROM releases WHERE id>? ORDER BY id LIMIT 1",
                         (release_id,)).fetchone()
        end = nxt["started_at"] if nxt else "9999"
        events = [dict(r) for r in db.execute(
            "SELECT * FROM audit_log WHERE ts>=? AND ts<? ORDER BY id",
            (rel["started_at"], end))]
        smoke = _smoke_rows(db, "release_id=? ORDER BY id", (release_id,))
        action = _next_action(db, rel if rel["status"] in state.OPEN_RELEASE else None)
    waves: dict[int, list] = {}
    for s in silos:
        silo_events = [e for e in events if e["silo"] == s.name]
        waves.setdefault(s.wave, []).append({
            "silo": s.name, "tenant": s.tenant,
            "touched": bool(silo_events),
            "events": silo_events,
            "smoke": [r for r in smoke if r["silo"] == s.name],
        })
    return {
        "release": dict(rel),
        "action_needed": action,
        "timeline": [e for e in events if e["silo"] is None],
        "waves": [{"wave": w, "silos": items} for w, items in sorted(waves.items())],
    }


@app.get("/api/silos/{name}")
def silo_detail(name: str, include_logs: bool = Query(True)):
    silos = {s.name: s for s in load_inventory()}
    if name not in silos:   # validate before it reaches kubectl
        raise HTTPException(404, f"unknown silo {name!r}")
    s = silos[name]
    live, cluster = _live()
    with _db() as db:
        row = _silo_rows(db, [s], live, cluster)[0]
        events = [dict(r) for r in db.execute(
            "SELECT * FROM audit_log WHERE silo=? ORDER BY id DESC LIMIT 30", (name,))]
        smoke = _smoke_rows(db, "silo=? ORDER BY id DESC LIMIT 25", (name,))
        rec = state.get(db, name)
    return {
        "silo": row,
        "previous_version": rec["previous_version"] if rec else None,
        "cluster": cluster,
        "events": events,
        "smoke": smoke,
        "log_error_lines": diagnostics.log_error_lines(name) if include_logs and cluster["ok"] else [],
    }


# ── Authentication ───────────────────────────────────────────────────────────
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=256)


def _token(authorization: str | None = Header(default=None)) -> str | None:
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:]
    return None


def current_user(token: str | None = Depends(_token)) -> str:
    with state.connect() as db:
        user = auth.session_user(db, token)
    if not user:
        raise HTTPException(401, "sign in required", headers={"WWW-Authenticate": "Bearer"})
    return user


def _permissions(user: str) -> list[str]:
    allowed = []
    for action in policy.load_policy().get("permissions", {}):
        try:
            policy.authorize(action, user)
            allowed.append(action)
        except policy.Denied:
            pass
    return allowed


@app.post("/api/auth/login")
def login(body: LoginIn):
    with state.connect() as db:
        try:
            session = auth.authenticate(db, body.username, body.password)
        except auth.AuthError as e:
            state.audit(db, "login-failed", None, str(e), who=body.username)
            raise HTTPException(401, str(e))
        state.audit(db, "login", None, "dashboard sign-in", who=body.username)
    return session


@app.post("/api/auth/logout", status_code=204)
def logout(token: str | None = Depends(_token), user: str = Depends(current_user)):
    with state.connect() as db:
        auth.logout(db, token)


@app.get("/api/auth/me")
def me(user: str = Depends(current_user)):
    roles = [r for r, members in policy.load_policy().get("roles", {}).items() if user in members]
    return {"username": user, "roles": roles, "can": _permissions(user)}


# ── Plan (read-only preview for confirm dialogs) ─────────────────────────────
@app.get("/api/plan/{version}")
def plan(version: str):
    try:
        planner.validate_version(version)
    except ValueError as e:
        raise HTTPException(422, str(e))
    silos = load_inventory()
    live, cluster = _live()
    if not cluster["ok"]:
        raise HTTPException(503, f"cluster unreachable: {cluster['error']}")
    with _db() as db:
        return planner.plan(db, silos, live, version)


# ── Actions ──────────────────────────────────────────────────────────────────
class ActionIn(BaseModel):
    version: str | None = None
    silo: str | None = None
    all: bool = False


@app.post("/api/actions/{action}", status_code=202)
def run_action(action: str, body: ActionIn, user: str = Depends(current_user)):
    with state.connect() as db:
        rel = state.open_release(db)
        try:
            policy.authorize(action, user)
            if action == "approve" and rel:
                policy.check_separation_of_duties(rel["actor"], user)
            argv = jobs.build_argv(action, body.model_dump(), rel)
        except policy.Denied as e:
            state.audit(db, "denied", None, f"{action} (dashboard): {e}", who=user)
            raise HTTPException(403, str(e))
        except jobs.JobError as e:
            raise HTTPException(422, str(e))
    try:
        job_id = jobs.start(action, argv, user)
    except jobs.JobError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id, "command": "shipctl " + " ".join(argv)}


@app.get("/api/jobs/{job_id}")
def job(job_id: int, user: str = Depends(current_user)):
    with state.connect() as db:
        jobs.ensure_schema(db)
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"job #{job_id} not found")
    return dict(row)


def main() -> None:
    import os

    import uvicorn
    # Always loopback-only (no auth on the read endpoints); only the port is configurable.
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("SHIPCTL_API_PORT", "8787")),
                log_level="warning")


if __name__ == "__main__":
    main()
