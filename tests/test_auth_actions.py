"""Sign-in, sessions and authenticated actions. No cluster: jobs.start is faked."""
import pytest
from fastapi.testclient import TestClient

from shipctl import api, auth, jobs, policy, state

POLICY = {
    "roles": {"operators": ["sam", "alice"], "approvers": ["alice"]},
    "permissions": {"rollout": "operators", "approve": "approvers", "rollback": "operators",
                    "pause": "operators", "verify": "operators"},
    "separation_of_duties": True,
}
PW = "correct-horse-battery"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "DB_PATH", tmp_path / "state.db")
    monkeypatch.setattr(policy, "load_policy", lambda *a, **k: POLICY)
    auth._failures.clear()
    with state.connect() as db:
        for u in ("sam", "alice", "eve"):
            auth.add_user(db, u, PW)
    started = []
    monkeypatch.setattr(jobs, "start", lambda action, argv, actor: started.append((action, argv, actor)) or 1)
    c = TestClient(api.app)
    c.started = started
    return c


def login(c, user, pw=PW):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    return r, {"Authorization": f"Bearer {r.json().get('token', '')}"}


# ── Passwords & sessions ─────────────────────────────────────────────────────
def test_password_hash_is_salted_and_verifies():
    a, b = auth.hash_password("same-password-123"), auth.hash_password("same-password-123")
    assert a != b and a.startswith("scrypt$")
    assert auth.verify_password("same-password-123", a)
    assert not auth.verify_password("wrong-password-123", a)


def test_short_password_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "DB_PATH", tmp_path / "s.db")
    with state.connect() as db, pytest.raises(auth.AuthError, match="at least"):
        auth.add_user(db, "bob", "short")


def test_same_error_for_unknown_user_and_wrong_password(client):
    r1, _ = login(client, "nobody", PW)
    r2, _ = login(client, "sam", "wrong-password-xyz")
    assert r1.status_code == r2.status_code == 401
    assert r1.json()["detail"] == r2.json()["detail"]   # no user enumeration


def test_lockout_after_repeated_failures(client):
    for _ in range(auth.MAX_FAILURES):
        login(client, "sam", "wrong-password-xyz")
    r, _ = login(client, "sam", PW)   # even the right password is refused for now
    assert r.status_code == 401 and "too many" in r.json()["detail"]


def test_token_is_stored_hashed_not_plain(client):
    r, _ = login(client, "sam")
    token = r.json()["token"]
    with state.connect() as db:
        stored = [row[0] for row in db.execute("SELECT token_hash FROM sessions")]
    assert token not in stored and len(stored) == 1


def test_logout_revokes_session(client):
    _, h = login(client, "sam")
    assert client.get("/api/auth/me", headers=h).status_code == 200
    assert client.post("/api/auth/logout", headers=h).status_code == 204
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_disabled_user_loses_access(client):
    _, h = login(client, "sam")
    with state.connect() as db:
        auth.disable_user(db, "sam")
    assert client.get("/api/auth/me", headers=h).status_code == 401


# ── Authorization on actions ─────────────────────────────────────────────────
def test_actions_require_sign_in(client):
    assert client.post("/api/actions/pause", json={}).status_code == 401


def test_me_reports_what_the_user_can_do(client):
    _, h = login(client, "alice")
    body = client.get("/api/auth/me", headers=h).json()
    assert set(body["roles"]) == {"operators", "approvers"}
    assert "approve" in body["can"]


def test_user_without_role_is_denied_and_audited(client):
    _, h = login(client, "eve")
    r = client.post("/api/actions/rollback", json={}, headers=h)
    assert r.status_code == 403
    with state.connect() as db:
        last = db.execute("SELECT actor, action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(last) == ("eve", "denied")


def test_operator_cannot_approve(client):
    _, h = login(client, "sam")
    assert client.post("/api/actions/approve", json={}, headers=h).status_code == 403


def test_release_starter_cannot_approve_own_release(client):
    with state.connect() as db:
        rid = state.start_release(db, "v2")
        db.execute("UPDATE releases SET actor='alice' WHERE id=?", (rid,))
        state.set_release(db, rid, "AWAITING_APPROVAL")
    _, h = login(client, "alice")
    r = client.post("/api/actions/approve", json={}, headers=h)
    assert r.status_code == 403 and "separation of duties" in r.json()["detail"]


def test_approve_targets_the_waiting_release_not_client_input(client):
    with state.connect() as db:
        rid = state.start_release(db, "v2")   # started by the OS user, not alice
        state.set_release(db, rid, "AWAITING_APPROVAL")
    _, h = login(client, "alice")
    r = client.post("/api/actions/approve", json={"version": "v999"}, headers=h)
    assert r.status_code == 202
    assert client.started[-1] == ("approve", ["rollout", "v2", "--approve"], "alice")


def test_rollout_version_is_validated(client):
    _, h = login(client, "sam")
    r = client.post("/api/actions/rollout", json={"version": "v1\n  hostNetwork: true"}, headers=h)
    assert r.status_code == 422 and not client.started


def test_unknown_action_rejected(client):
    _, h = login(client, "alice")
    assert client.post("/api/actions/delete_everything", json={}, headers=h).status_code == 403


def test_job_output_requires_sign_in(client):
    assert client.get("/api/jobs/1").status_code == 401


# ── Job runner (real subprocess, isolated DB) ────────────────────────────────
def _wait(job_id, timeout=60):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with state.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row["status"] != "RUNNING":
            return row
        time.sleep(0.3)
    raise AssertionError("job did not finish")


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    path = tmp_path / "jobs.db"
    monkeypatch.setattr(state, "DB_PATH", path)
    monkeypatch.setenv("SHIPCTL_STATE_DB", str(path))   # the child process uses it too
    return path


def test_job_runs_cli_and_records_success(isolated_db):
    row = _wait(jobs.start("help", ["--help"], "sam"))
    assert row["status"] == "SUCCEEDED" and row["exit_code"] == 0
    assert "rollout" in row["output"] and "\x1b[" not in row["output"]   # no ANSI codes


def test_job_records_failure_exit_code(isolated_db):
    row = _wait(jobs.start("rollout", ["rollout", "not-a-version"], "sam"))
    assert row["status"] == "FAILED" and row["exit_code"] == 1
    assert "invalid version" in row["output"]


def test_only_one_job_at_a_time_but_pause_always_allowed(isolated_db):
    with state.connect() as db:
        jobs.ensure_schema(db)
        db.execute("INSERT INTO jobs (action, argv, actor, status, started_at) "
                   "VALUES ('rollout', 'x', 'sam', 'RUNNING', 't')")
        db.commit()
    with pytest.raises(jobs.JobError, match="still running"):
        jobs.start("rollback", ["rollback"], "sam")
    _wait(jobs.start("pause", ["--help"], "sam"))   # pause bypasses the job lock


def test_interrupted_jobs_are_marked_on_restart(isolated_db):
    with state.connect() as db:
        jobs.ensure_schema(db)
        db.execute("INSERT INTO jobs (action, argv, actor, status, started_at) "
                   "VALUES ('rollout', 'x', 'sam', 'RUNNING', 't')")
        db.commit()
        jobs.mark_interrupted(db)
        assert db.execute("SELECT status FROM jobs").fetchone()[0] == "INTERRUPTED"
