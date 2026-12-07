"""Unit tests for shipctl's safety logic. No cluster needed: run with `pytest`."""
import pytest

from shipctl import deploy, inventory, kube, policy, state

POLICY = {
    "roles": {"operators": ["sam", "alice"], "approvers": ["alice", "bob"]},
    "permissions": {"rollout": "operators", "approve": "approvers", "rollback": "operators"},
    "separation_of_duties": True,
}


# ── RBAC ────────────────────────────────────────────────────────────────────
def test_operator_can_rollout():
    policy.authorize("rollout", "sam", POLICY)


def test_non_approver_cannot_approve():
    with pytest.raises(policy.Denied, match="requires role 'approvers'"):
        policy.authorize("approve", "sam", POLICY)


def test_unknown_action_is_denied_by_default():
    with pytest.raises(policy.Denied, match="default deny"):
        policy.authorize("delete_everything", "alice", POLICY)


def test_release_starter_cannot_approve_own_release():
    with pytest.raises(policy.Denied, match="separation of duties"):
        policy.check_separation_of_duties(release_actor="alice", who="alice", policy=POLICY)


def test_different_approver_is_allowed():
    policy.check_separation_of_duties(release_actor="sam", who="alice", policy=POLICY)


# ── Migration lint ──────────────────────────────────────────────────────────
@pytest.fixture
def migrations(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, "MIGRATIONS", tmp_path)
    return tmp_path


def test_additive_migration_passes(migrations):
    (migrations / "001.sql").write_text("ALTER TABLE t ADD COLUMN c TEXT;\n"
                                        "ALTER TABLE t ALTER COLUMN x DROP NOT NULL;")
    assert deploy.lint_migrations({"a": "v1"}) == []


@pytest.mark.parametrize("sql", [
    "ALTER TABLE t DROP COLUMN c;",
    "ALTER TABLE t RENAME COLUMN a TO b;",
    "ALTER TABLE t ALTER COLUMN a TYPE int;",
    "ALTER TABLE t ALTER COLUMN a SET NOT NULL;",
    "DROP TABLE t;",
])
def test_unguarded_destructive_migration_is_blocked(migrations, sql):
    (migrations / "002.sql").write_text(sql)
    [problem] = deploy.lint_migrations({"a": "v1"})
    assert "breaks rollback" in problem


def test_destructive_words_in_comments_are_ignored(migrations):
    (migrations / "001.sql").write_text("-- later we will DROP COLUMN item\nSELECT 1;")
    assert deploy.lint_migrations({"a": "v1"}) == []


def test_contract_blocked_while_any_silo_is_behind(migrations):
    (migrations / "003.sql").write_text("-- contract: requires-all-silos >= v5\n"
                                        "ALTER TABLE t DROP COLUMN item;")
    [problem] = deploy.lint_migrations({"a": "v5", "b": "v4.1", "c": None})
    assert "b=v4.1" in problem and "c=None" in problem and "a=" not in problem


def test_contract_allowed_when_all_silos_caught_up(migrations):
    (migrations / "003.sql").write_text("-- contract: requires-all-silos >= v5\n"
                                        "ALTER TABLE t DROP COLUMN item;")
    assert deploy.lint_migrations({"a": "v5", "b": "v5.2", "c": "v10"}) == []


def test_versions_compare_numerically():
    k = deploy.version_key
    assert k("v10") > k("v9") > k("v3.1") > k("v3")


# ── Health: rollout_complete ────────────────────────────────────────────────
def _dep(replicas=1, gen=1, observed=1, updated=1, total=1, available=1):
    return {"spec": {"replicas": replicas}, "metadata": {"generation": gen},
            "status": {"observedGeneration": observed, "updatedReplicas": updated,
                       "replicas": total, "availableReplicas": available}}


def test_healthy_deployment():
    assert kube.rollout_complete(_dep())


def test_scaled_to_zero_is_not_healthy():          # the Phase 3 bug
    assert not kube.rollout_complete(_dep(replicas=0, updated=0, total=0, available=0))


def test_stuck_update_is_not_healthy():            # old pod serving, new one can't start
    assert not kube.rollout_complete(_dep(updated=0, total=2))


def test_unobserved_spec_change_is_not_healthy():
    assert not kube.rollout_complete(_dep(gen=2, observed=1))


# ── Inventory ───────────────────────────────────────────────────────────────
def test_inventory_rejects_duplicate_silos(tmp_path):
    f = tmp_path / "inv.yaml"
    f.write_text("silos:\n"
                 "  - {name: a, tenant: A, wave: 1, region: us}\n"
                 "  - {name: a, tenant: A2, wave: 2, region: us}\n")
    with pytest.raises(ValueError, match="duplicate"):
        inventory.load_inventory(f)


def test_inventory_sorted_by_wave(tmp_path):
    f = tmp_path / "inv.yaml"
    f.write_text("silos:\n"
                 "  - {name: late, tenant: L, wave: 3, region: us}\n"
                 "  - {name: canary, tenant: C, wave: 1, region: us}\n")
    assert [s.name for s in inventory.load_inventory(f)] == ["canary", "late"]


# ── State store ─────────────────────────────────────────────────────────────
@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "DB_PATH", tmp_path / "state.db")
    with state.connect() as conn:
        yield conn


def test_previous_version_survives_later_updates(db):
    state.put(db, "acme", "v2", state.SiloState.DEPLOYING, previous_version="v1")
    state.put(db, "acme", "v2", state.SiloState.FAILED)       # no previous given
    assert state.get(db, "acme")["previous_version"] == "v1"  # rollback target kept


def test_only_one_open_release_acts_as_lock(db):
    rid = state.start_release(db, "v2")
    assert state.open_release(db)["id"] == rid
    state.set_release(db, rid, "SUCCEEDED")
    assert state.open_release(db) is None


def test_second_open_release_is_refused_by_the_database(db):
    rid = state.start_release(db, "v2")
    with pytest.raises(state.ReleaseLocked, match=f"#{rid}"):
        state.start_release(db, "v3")
    state.set_release(db, rid, "SUCCEEDED")            # closed: the lock is free again
    state.start_release(db, "v3")


def test_lock_holds_across_two_operators_racing(db):
    # Two separate connections (two terminals). Both check first, see no open release,
    # then both try to start: exactly one wins, whatever the timing.
    with state.connect() as other:
        assert state.open_release(db) is None and state.open_release(other) is None
        state.start_release(db, "v2")
        with pytest.raises(state.ReleaseLocked):
            state.start_release(other, "v2")
    assert db.execute("SELECT count(*) FROM releases").fetchone()[0] == 1


def test_readonly_connection_cannot_write(db):
    with state.connect(readonly=True) as ro:
        with pytest.raises(Exception, match="readonly"):
            ro.execute("INSERT INTO audit_log (ts, actor, action) VALUES ('t','x','tamper')")


def test_smoke_results_are_recorded_even_when_job_errors(db):
    state.record_smoke(db, "acme", "v2", "rollout",
                       [{"check": "readiness", "pass": True, "ms": 5, "attempts": 1, "detail": "ok"}],
                       release_id=1)
    state.record_smoke(db, "globex", "v2", "rollout", [], error="smoke job timed out", release_id=1)
    rows = db.execute("SELECT silo, check_name, passed FROM smoke_results ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("acme", "readiness", 1), ("globex", "smoke_job", 0)]
