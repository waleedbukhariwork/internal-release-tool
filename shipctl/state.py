"""State store: what shipctl believes about each silo, plus an append-only audit log.

Stored in SQLite here; in production this would be Postgres.
"""
import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum

from .inventory import ROOT
from .policy import actor

# SHIPCTL_STATE_DB: alternate location (tests, or a mounted volume in a container).
DB_PATH = Path(os.environ.get("SHIPCTL_STATE_DB") or ROOT / ".shipctl" / "state.db")


class SiloState(str, Enum):
    HEALTHY = "HEALTHY"      # running the recorded version, all pods ready
    DEGRADED = "DEGRADED"    # deployed, but app or database not ready
    MISSING = "MISSING"      # in the inventory, but nothing deployed
    # Release states (used by the rollout command in phase 4):
    PENDING = "PENDING"
    DEPLOYING = "DEPLOYING"
    VERIFYING = "VERIFYING"
    FAILED = "FAILED"
    ROLLING_BACK = "ROLLING_BACK"
    ROLLED_BACK = "ROLLED_BACK"


SCHEMA = """
CREATE TABLE IF NOT EXISTS silo_state (
    silo        TEXT PRIMARY KEY,
    version     TEXT,              -- version shipctl last deployed / adopted
    previous_version TEXT,         -- last known-good version (rollback target)
    state       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS releases (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    version      TEXT NOT NULL,
    status       TEXT NOT NULL,     -- RUNNING | AWAITING_APPROVAL | PAUSED | HALTED | SUCCEEDED
    actor        TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    note         TEXT
);
CREATE TABLE IF NOT EXISTS smoke_results (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id  INTEGER,           -- NULL for runs outside a release (e.g. verify)
    silo        TEXT NOT NULL,
    version     TEXT NOT NULL,
    context     TEXT NOT NULL,     -- rollout | rollback | verify | provision
    check_name  TEXT NOT NULL,
    passed      INTEGER NOT NULL,
    ms          INTEGER,
    attempts    INTEGER,
    detail      TEXT,
    ts          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    silo    TEXT,
    detail  TEXT
);
"""

# A release is "open" (holds the lock) while in one of these states.
OPEN_RELEASE = ("RUNNING", "AWAITING_APPROVAL", "PAUSED", "HALTED")

# The release lock, enforced BY THE DATABASE: at most one row may be open.
# Checking "is a release open?" and then inserting is not enough on its own: two
# operators starting at the same moment can both pass the check (a race). With this
# partial unique index, the second INSERT fails, whatever the timing.
# (Same pattern works in Postgres: a unique index on a constant, WHERE status is open.)
LOCK_INDEX = ("CREATE UNIQUE INDEX IF NOT EXISTS one_open_release ON releases((1)) "
              f"WHERE status IN ({', '.join(repr(s) for s in OPEN_RELEASE)})")


class ReleaseLocked(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(readonly: bool = False):
    """readonly=True opens the DB with SQLite's mode=ro: writes fail at the database
    level, not just by convention. Used by the agent-facing MCP server."""
    if readonly:
        if not DB_PATH.exists():
            raise FileNotFoundError("no shipctl state yet: run `shipctl status` once")
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
        return
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(silo_state)")}
    if "previous_version" not in cols:   # upgrade a DB created by an older shipctl
        conn.execute("ALTER TABLE silo_state ADD COLUMN previous_version TEXT")
    try:
        conn.execute(LOCK_INDEX)
    except sqlite3.IntegrityError:
        conn.close()
        raise RuntimeError("state store has more than one open release: resolve by hand "
                           "(only one release may be open) before running shipctl")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get(conn, silo: str):
    return conn.execute("SELECT * FROM silo_state WHERE silo = ?", (silo,)).fetchone()


def put(conn, silo: str, version: str | None, state: SiloState,
        previous_version: str | None = None):
    conn.execute(
        """INSERT INTO silo_state (silo, version, previous_version, state, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(silo) DO UPDATE SET version=excluded.version,
               previous_version=COALESCE(excluded.previous_version, silo_state.previous_version),
               state=excluded.state, updated_at=excluded.updated_at""",
        (silo, version, previous_version, state.value, now()),
    )
    conn.commit()   # every step is saved immediately: a crash never loses state


def audit(conn, action: str, silo: str | None = None, detail: str = "", who: str | None = None):
    """Append an audit entry. `who` overrides the CLI actor (used by the API for the
    signed-in web user)."""
    conn.execute(
        "INSERT INTO audit_log (ts, actor, action, silo, detail) VALUES (?, ?, ?, ?, ?)",
        (now(), who or actor(), action, silo, detail),
    )
    conn.commit()


def recent_audit(conn, limit: int = 10):
    return conn.execute(
        "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


# ── Releases ────────────────────────────────────────────────────────────────
def open_release(conn):
    """The release in progress, if any. Only one at a time (acts as a lock)."""
    return conn.execute(
        f"SELECT * FROM releases WHERE status IN ({','.join('?' * len(OPEN_RELEASE))}) "
        "ORDER BY id DESC LIMIT 1", OPEN_RELEASE,
    ).fetchone()


def latest_release(conn):
    return conn.execute("SELECT * FROM releases ORDER BY id DESC LIMIT 1").fetchone()


def start_release(conn, version: str) -> int:
    """Open a new release, taking the lock. Raises ReleaseLocked if one is already open."""
    try:
        cur = conn.execute(
            "INSERT INTO releases (version, status, actor, started_at, updated_at) "
            "VALUES (?, 'RUNNING', ?, ?, ?)", (version, actor(), now(), now()),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        rel = open_release(conn)
        raise ReleaseLocked(f"release #{rel['id']} ({rel['version']}) is already open"
                            if rel else "another release is already open")
    conn.commit()   # take the lock NOW, so others see it immediately
    return cur.lastrowid


def set_release(conn, release_id: int, status: str, note: str = ""):
    conn.execute("UPDATE releases SET status=?, note=?, updated_at=? WHERE id=?",
                 (status, note, now(), release_id))
    conn.commit()   # visible immediately to `shipctl status` / `pause` in other terminals


def release_status(conn, release_id: int) -> str:
    return conn.execute("SELECT status FROM releases WHERE id=?", (release_id,)).fetchone()[0]


def get_release(conn, release_id: int):
    return conn.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()


# ── Smoke results (QA reporting) ────────────────────────────────────────────
def record_smoke(conn, silo: str, version: str, context: str, checks: list[dict],
                 error: str = "", release_id: int | None = None):
    ts = now()
    rows = [(release_id, silo, version, context, c["check"], int(bool(c["pass"])),
             c.get("ms"), c.get("attempts"), str(c.get("detail", ""))[:500], ts) for c in checks]
    if error and not checks:   # job timed out / logs unreadable: still leave evidence
        rows.append((release_id, silo, version, context, "smoke_job", 0, None, None, error[:500], ts))
    conn.executemany(
        "INSERT INTO smoke_results (release_id, silo, version, context, check_name, passed, "
        "ms, attempts, detail, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
