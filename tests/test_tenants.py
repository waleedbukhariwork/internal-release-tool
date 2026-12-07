"""Tenant provisioning: validation, preflight, resume after failure, cleanup rules.
A fake cluster stands in for kubectl, so no Kubernetes is needed."""
import json

import pytest

from shipctl import deploy, inventory, planner, policy, state, tenants
from shipctl.kube import KubeError

INVENTORY = """# test inventory
silos:
  - name: acme
    tenant: Acme Corp
    wave: 1
    region: us

  - name: globex
    tenant: Globex Inc
    wave: 2
    region: eu
"""


class FakeCluster:
    def __init__(self):
        self.namespaces: dict[str, dict] = {}
        self.secrets: set[str] = set()
        self.secret_creates = 0
        self.calls: list[tuple] = []

    def kubectl(self, *args, input=None, timeout=60):
        self.calls.append(args)
        if args[:2] == ("get", "namespace"):
            if args[2] not in self.namespaces:
                raise KubeError(f'Error from server (NotFound): namespaces "{args[2]}" not found')
            return json.dumps({"metadata": {"name": args[2], "labels": self.namespaces[args[2]]}})
        if args[:2] == ("get", "secret"):
            if args[4] not in self.secrets:
                raise KubeError('Error from server (NotFound): secrets "db-credentials" not found')
            return "secret/db-credentials"
        if args[0] in ("apply", "create") and input:
            obj = json.loads(input)
            if obj["kind"] == "Namespace":
                self.namespaces[obj["metadata"]["name"]] = obj["metadata"]["labels"]
            if obj["kind"] == "Secret":
                assert args[0] == "create"
                self.secret_creates += 1
                self.secrets.add(obj["metadata"]["namespace"])
            return ""
        if args[:2] == ("delete", "namespace"):
            self.namespaces.pop(args[2], None)
            self.secrets.discard(args[2])
        return ""


@pytest.fixture
def env(tmp_path, monkeypatch):
    inv = tmp_path / "inventory.yaml"
    inv.write_text(INVENTORY)
    monkeypatch.setattr(inventory, "INVENTORY_FILE", inv)
    monkeypatch.setattr(state, "DB_PATH", tmp_path / "state.db")

    cluster = FakeCluster()
    monkeypatch.setattr(tenants, "kubectl", cluster.kubectl)
    monkeypatch.setattr(deploy, "artifact_exists", lambda v: True)
    monkeypatch.setattr(deploy, "run_migrations", lambda silo: ["001_create_orders.sql"])
    deployed = []
    monkeypatch.setattr(deploy, "deploy_app",
                        lambda silo, version, region=None: deployed.append((silo, version, region)))
    cluster.smoke_ok = True
    monkeypatch.setattr(deploy, "run_smoke", lambda silo, version: deploy.SmokeResult(
        cluster.smoke_ok, [{"check": "create_order", "pass": cluster.smoke_ok, "ms": 1}]))
    cluster.deployed = deployed

    with state.connect() as db:
        for s in ("acme", "globex"):
            state.put(db, s, "v5", state.SiloState.HEALTHY)
        yield db, cluster, inv


def create(db, **kw):
    args = dict(name="umbrella", tenant="Umbrella Ltd", region="uk", who="sam", log=lambda m: None)
    args.update(kw)
    return tenants.create(db, **args)


# ── Input validation ────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["Umbrella", "kube-system", "default", "a_b", "-x", "a" * 41, ""])
def test_bad_silo_names_rejected(env, name):
    db, cluster, _ = env
    with pytest.raises(tenants.TenantError, match="invalid silo name"):
        create(db, name=name)
    assert cluster.calls == []                       # rejected before touching the cluster


def test_yaml_injection_in_tenant_name_rejected(env):
    db, cluster, inv = env
    with pytest.raises(tenants.TenantError, match="invalid tenant name"):
        create(db, tenant="Evil\n    wave: 1")
    assert "Evil" not in inv.read_text()


def test_unsupported_region_rejected(env):
    db, _, _ = env
    with pytest.raises(tenants.TenantError, match="unsupported region"):
        create(db, region="mars")


# ── Happy path ──────────────────────────────────────────────────────────────
def test_provision_registers_silo_only_after_smoke_gate(env):
    db, cluster, inv = env
    assert create(db) == "READY"

    # joins at the fleet version, in the last wave, with its own region
    assert cluster.deployed == [("umbrella", "v5", "uk")]
    added = {s.name: s for s in inventory.load_inventory(inv)}["umbrella"]
    assert added == inventory.Silo("umbrella", "Umbrella Ltd", 2, "uk")
    assert "# test inventory" in inv.read_text()     # comments survive
    assert state.get(db, "umbrella")["version"] == "v5"
    assert cluster.namespaces["umbrella"]["app.kubernetes.io/managed-by"] == "shipctl"
    actions = [r["action"] for r in db.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions[-1] == "tenant-ready" and "tenant-start" in actions


def test_rerun_after_ready_is_a_no_op(env):
    db, cluster, _ = env
    create(db)
    n = len(cluster.calls)
    assert create(db) == "READY"
    assert len(cluster.calls) == n


# ── Failure, resume, cleanup ────────────────────────────────────────────────
def test_failed_smoke_leaves_silo_out_of_inventory_then_resume_works(env):
    db, cluster, inv = env
    cluster.smoke_ok = False
    with pytest.raises(tenants.TenantError, match="step 'smoke'"):
        create(db)
    assert "umbrella" not in inv.read_text()          # releases will not target it
    assert tenants.get(db, "umbrella")["status"] == "FAILED"

    cluster.smoke_ok = True                            # "fix the cause"
    assert create(db) == "READY"                       # same command resumes
    assert cluster.secret_creates == 1                 # password NOT regenerated
    assert "umbrella" in inv.read_text()


def test_resume_with_different_settings_refused(env):
    db, cluster, _ = env
    cluster.smoke_ok = False
    with pytest.raises(tenants.TenantError):
        create(db)
    with pytest.raises(tenants.TenantError, match="earlier attempt used"):
        create(db, region="eu")


def test_existing_namespace_not_created_by_us_is_never_adopted(env):
    db, cluster, _ = env
    cluster.namespaces["umbrella"] = {"team": "someone-else"}
    with pytest.raises(tenants.TenantError, match="refusing to adopt"):
        create(db)
    assert cluster.secret_creates == 0


def test_no_provisioning_during_an_open_release(env):
    db, _, _ = env
    state.start_release(db, "v6")
    with pytest.raises(tenants.TenantError, match="is open"):
        create(db)


def test_no_provisioning_while_fleet_is_on_mixed_versions(env):
    db, _, _ = env
    state.put(db, "globex", "v4.1", state.SiloState.ROLLED_BACK)
    with pytest.raises(tenants.TenantError, match="not on one version"):
        create(db)


def test_release_blocked_while_tenant_is_provisioning(env):
    db, _, _ = env
    assert planner.release_blocker(db, inventory.load_inventory(), "v6") is None
    tenants.ensure_schema(db)
    db.execute("INSERT INTO tenants VALUES ('umbrella','U','uk',2,'v5','PROVISIONING',"
               "'database','sam','','t','t')")
    blocker = planner.release_blocker(db, inventory.load_inventory(), "v6")
    assert "being provisioned" in blocker


def test_cleanup_needs_a_second_person(env):
    db, cluster, _ = env
    cluster.smoke_ok = False
    with pytest.raises(tenants.TenantError):
        create(db)                                     # started by sam
    with pytest.raises(policy.Denied, match="separation of duties"):
        tenants.cleanup(db, "umbrella", who="sam", log=lambda m: None)
    tenants.cleanup(db, "umbrella", who="alice", log=lambda m: None)
    assert "umbrella" not in cluster.namespaces
    assert tenants.get(db, "umbrella")["status"] == "CLEANED_UP"


def test_cleanup_refuses_a_live_silo(env):
    db, cluster, _ = env
    create(db)
    with pytest.raises(tenants.TenantError, match="live customer silo"):
        tenants.cleanup(db, "umbrella", who="alice", log=lambda m: None)
    assert "umbrella" in cluster.namespaces


def test_cleanup_refuses_what_shipctl_did_not_create(env):
    db, _, _ = env
    with pytest.raises(tenants.TenantError, match="only cleans up what it created"):
        tenants.cleanup(db, "acme", who="alice", log=lambda m: None)


# ── Inventory writer ────────────────────────────────────────────────────────
def test_inventory_add_is_idempotent_and_rejects_conflicts(env):
    _, _, inv = env
    s = inventory.Silo("umbrella", "Umbrella Ltd", 2, "uk")
    assert inventory.add_silo(s, inv) is True
    assert inventory.add_silo(s, inv) is False
    with pytest.raises(ValueError, match="different settings"):
        inventory.add_silo(inventory.Silo("umbrella", "Other", 2, "uk"), inv)


def test_inventory_refuses_a_value_that_does_not_round_trip(env):
    _, _, inv = env
    before = inv.read_text()
    # Bypasses tenants.validate on purpose: the writer must protect itself too.
    with pytest.raises(Exception):
        inventory.add_silo(inventory.Silo("umbrella\n  - name: acme", "X", 2, "uk"), inv)
    assert inv.read_text() == before
    assert not inv.with_name(inv.name + ".tmp").exists()
