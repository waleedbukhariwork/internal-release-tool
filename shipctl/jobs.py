"""Background jobs: run a whitelisted shipctl CLI command on behalf of a signed-in user.

Why run the CLI instead of calling functions directly? The CLI is the one place where
RBAC, separation of duties, release locking and auditing are enforced. The dashboard
gets exactly the same safety as a terminal, with no second code path to keep in sync.

- Commands are built from a fixed whitelist; arguments are validated; no shell.
- The verified username is passed as the actor (SHIPCTL_ACTOR), so the audit log
  shows the real person, and the CLI re-checks their permissions.
- One job at a time (except `pause`, which must work while a rollout runs).
- Output is captured and stored, so the UI can show progress and the result.
"""
import os
import re
import subprocess
import sys
import threading
import time

from . import planner, state
from .inventory import ROOT, load_inventory

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    action      TEXT NOT NULL,
    argv        TEXT NOT NULL,
    actor       TEXT NOT NULL,
    status      TEXT NOT NULL,      -- RUNNING | SUCCEEDED | FAILED | INTERRUPTED
    exit_code   INTEGER,
    output      TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL,
    finished_at TEXT
);
"""
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MAX_OUTPUT = 200_000
_lock = threading.Lock()   # serializes "check no job running + insert"


class JobError(Exception):
    pass


def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)


def mark_interrupted(conn) -> None:
    """On API start: jobs left RUNNING by a crashed process can't still be running."""
    ensure_schema(conn)
    conn.execute("UPDATE jobs SET status='INTERRUPTED', finished_at=? WHERE status='RUNNING'",
                 (state.now(),))
    conn.commit()


def build_argv(action: str, params: dict, open_release) -> list[str]:
    """Whitelisted command for an action. Raises JobError on bad input."""
    if action == "rollout":
        version = params.get("version", "")
        try:
            planner.validate_version(version)
        except ValueError as e:
            raise JobError(str(e))
        return ["rollout", version]
    if action == "approve":
        # The server decides WHAT is approved: the release that is actually waiting.
        if not open_release or open_release["status"] != "AWAITING_APPROVAL":
            raise JobError("no release is waiting for approval")
        return ["rollout", open_release["version"], "--approve"]
    if action == "rollback":
        return ["rollback", "--all"] if params.get("all") else ["rollback"]
    if action == "pause":
        return ["pause"]
    if action == "verify":
        silo = params.get("silo", "")
        if silo not in {s.name for s in load_inventory()}:
            raise JobError(f"unknown silo {silo!r}")
        return ["verify", silo]
    raise JobError(f"unknown action {action!r}")


def start(action: str, argv: list[str], actor: str) -> int:
    with _lock, state.connect() as db:
        ensure_schema(db)
        if action != "pause":
            busy = db.execute("SELECT id, action FROM jobs WHERE status='RUNNING'").fetchone()
            if busy:
                raise JobError(f"job #{busy['id']} ({busy['action']}) is still running")
        cur = db.execute(
            "INSERT INTO jobs (action, argv, actor, status, started_at) VALUES (?, ?, ?, 'RUNNING', ?)",
            (action, " ".join(["shipctl", *argv]), actor, state.now()))
        db.commit()
        job_id = cur.lastrowid
    threading.Thread(target=_run, args=(job_id, argv, actor), daemon=True).start()
    return job_id


def _run(job_id: int, argv: list[str], actor: str) -> None:
    env = {**os.environ, "SHIPCTL_ACTOR": actor, "NO_COLOR": "1", "TERM": "dumb",
           "COLUMNS": "100", "PYTHONUNBUFFERED": "1"}
    out: list[str] = []
    code = None
    try:
        proc = subprocess.Popen([sys.executable, "-m", "shipctl.cli", *argv], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        last_flush = 0.0
        for line in proc.stdout:   # stream: the UI shows progress while it runs
            out.append(ANSI.sub("", line))
            if time.monotonic() - last_flush > 1:
                _save(job_id, out)
                last_flush = time.monotonic()
        code = proc.wait()
    except Exception as e:   # never leave a job stuck in RUNNING
        out.append(f"\n[job runner error: {type(e).__name__}: {e}]\n")
    with state.connect() as db:
        db.execute("UPDATE jobs SET status=?, exit_code=?, output=?, finished_at=? WHERE id=?",
                   ("SUCCEEDED" if code == 0 else "FAILED", code,
                    "".join(out)[-MAX_OUTPUT:], state.now(), job_id))
        db.commit()


def _save(job_id: int, out: list[str]) -> None:
    with state.connect() as db:
        db.execute("UPDATE jobs SET output=? WHERE id=?", ("".join(out)[-MAX_OUTPUT:], job_id))
        db.commit()
