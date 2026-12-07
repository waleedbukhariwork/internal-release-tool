"""Dashboard API tests: no cluster needed (kube calls are faked)."""
import pytest
from fastapi.testclient import TestClient

from shipctl import api, kube, state


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "DB_PATH", tmp_path / "state.db")
    with state.connect() as db:   # seed: 3 silos, a release awaiting approval
        for name, v in [("acme", "v2"), ("globex", "v1"), ("initech", "v1")]:
            state.put(db, name, v, state.SiloState.HEALTHY, previous_version="v1")
        rid = state.start_release(db, "v2")
        state.audit(db, "release-start", None, f"#{rid} v2")
        state.audit(db, "deploy-start", "acme", "v1 -> v2")
        state.record_smoke(db, "acme", "v2", "rollout",
                           [{"check": "readiness", "pass": True, "ms": 3, "attempts": 1}], "", rid)
        state.set_release(db, rid, "AWAITING_APPROVAL", "before wave 2")
    live = {n: kube.LiveSilo(v, True, True)
            for n, v in [("acme", "v2"), ("globex", "v1"), ("initech", "v1")]}
    monkeypatch.setattr(kube, "read_all", lambda: live)
    monkeypatch.setattr(api.diagnostics, "log_error_lines", lambda silo: ["KeyError: 'eu'"])
    return TestClient(api.app)


def test_overview_shows_the_action_a_human_must_take(client):
    body = client.get("/api/overview").json()
    assert body["cluster"]["ok"] is True
    assert [s["silo"] for s in body["silos"]] == ["acme", "globex", "initech"]
    assert body["action_needed"]["kind"] == "approval"
    assert body["action_needed"]["command"] == "shipctl rollout v2 --approve"


def test_cluster_down_is_shown_not_hidden(client, monkeypatch):
    def down():
        raise kube.KubeError("TLS handshake timeout")
    monkeypatch.setattr(kube, "read_all", down)
    body = client.get("/api/overview").json()
    assert body["cluster"]["ok"] is False
    assert all(s["observed_health"] == "UNKNOWN" and s["live_version"] is None
               for s in body["silos"])


def test_release_detail_groups_smoke_results_by_wave(client):
    body = client.get("/api/releases/1").json()
    acme = body["waves"][0]["silos"][0]
    assert acme["silo"] == "acme" and acme["touched"] is True
    assert acme["smoke"][0]["check_name"] == "readiness"
    assert body["waves"][1]["silos"][0]["touched"] is False


def test_unknown_silo_is_rejected_before_kubectl(client):
    assert client.get("/api/silos/kube-system").status_code == 404


def test_writes_only_exist_under_auth_and_actions(client):
    for route in api.app.routes:
        methods = getattr(route, "methods", set()) or set()
        if methods - {"GET", "HEAD"}:
            assert route.path.startswith(("/api/auth/", "/api/actions/")), (route.path, methods)


def test_every_action_route_requires_sign_in(client):
    action_routes = [r for r in api.app.routes if getattr(r, "path", "").startswith("/api/actions/")]
    assert action_routes
    for r in action_routes:
        deps = [d.call for d in r.dependant.dependencies]
        assert api.current_user in deps, r.path


def test_old_state_db_without_smoke_table_still_works(client):
    # Simulate a state DB created by an older shipctl (before smoke_results existed).
    with state.connect() as db:
        db.execute("DROP TABLE smoke_results")
    assert client.get("/api/releases/1").status_code == 200
    assert client.get("/api/silos/acme").json()["smoke"] == []


def test_halted_release_with_no_failed_silos_offers_resume(client):
    with state.connect() as db:
        rel = state.open_release(db)
        state.set_release(db, rel["id"], "HALTED", "acme failed")   # acme already re-verified
    action = client.get("/api/overview").json()["action_needed"]
    assert action["kind"] == "halted" and action["failed_silos"] == []
    assert action["command"] == "shipctl rollout v2" and "ready to resume" in action["title"]


def test_no_resume_offered_while_a_silo_is_still_verifying(client):
    with state.connect() as db:
        rel = state.open_release(db)
        state.set_release(db, rel["id"], "HALTED", "acme failed")
        state.put(db, "acme", "v2", state.SiloState.VERIFYING)   # re-verify in progress
    action = client.get("/api/overview").json()["action_needed"]
    assert action["kind"] == "busy" and action["command"] is None
    assert "acme in progress" in action["title"]
