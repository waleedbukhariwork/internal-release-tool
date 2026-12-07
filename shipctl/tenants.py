"""Tenant provisioning: create a new customer silo, prove it works, then register it.

Order of steps (each one idempotent, progress saved after each):
  0. validate + preflight        nothing is changed if any check fails
  1. namespace + quota + labels  labelled "managed-by: shipctl", so we never adopt
                                 (or later delete) a namespace someone else made
  2. database secret             created ONCE, random, never printed; never regenerated,
                                 or the existing database would reject the new password
  3. Postgres                    wait until ready
  4. migrations                  the same runner releases use
  5. app at the FLEET version    a new tenant joins at the version everyone else runs
  6. smoke gate                  the same tests a release uses
  7. register in inventory.yaml  LAST: releases only ever target silos that passed 1-6

If a step fails, the tenant is marked FAILED and nothing else is touched. Fix the
cause and re-run the same command: finished steps are no-ops, so it resumes.
Throwing away a failed attempt is `cleanup`, a separate action that needs an approver
other than the person who started it (destructive actions need a second person).
"""
import json
import re
import secrets
from typing import Callable

from . import deploy, inventory, kube, planner, policy, state
from .inventory import ROOT, Silo
from .kube import KubeError, kubectl
from .state import SiloState

POSTGRES_MANIFEST = ROOT / "k8s" / "app" / "postgres.yaml"

# Silo name = Kubernetes namespace name, so it must be a DNS label (same rule as deploy.py).
NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?")
RESERVED_NAMES = {"default", "platform"}          # plus anything starting with "kube-"
# Display name: letters, digits and a few punctuation marks. No newlines, colons or
# quotes-that-matter: it ends up in inventory.yaml.
TENANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,&'-]{0,63}")
# Regions the app has configuration for (app/main.py TAX_RATES). Production: read this
# from the configuration service instead of keeping a copy here.
SUPPORTED_REGIONS = {"us", "uk", "eu"}
# Same budget as k8s/silos.yaml: one tenant cannot starve the others.
QUOTA = {"requests.cpu": "500m", "requests.memory": "512Mi", "pods": "10"}
MANAGED_BY = ("app.kubernetes.io/managed-by", "shipctl")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
    name        TEXT PRIMARY KEY,
    tenant      TEXT NOT NULL,
    region      TEXT NOT NULL,
    wave        INTEGER NOT NULL,
    version     TEXT NOT NULL,
    status      TEXT NOT NULL,     -- PROVISIONING | READY | FAILED | CLEANED_UP
    step        TEXT,              -- last step started (for humans debugging a failure)
    actor       TEXT NOT NULL,     -- who started it (cleanup needs someone else)
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""
RESUMABLE = ("PROVISIONING", "FAILED")


class TenantError(Exception):
    pass


Log = Callable[[str], None]


# ── State ───────────────────────────────────────────────────────────────────
def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)


def get(conn, name: str):
    ensure_schema(conn)
    return conn.execute("SELECT * FROM tenants WHERE name=?", (name,)).fetchone()


def list_all(conn) -> list:
    ensure_schema(conn)
    return conn.execute("SELECT * FROM tenants ORDER BY created_at").fetchall()


def in_progress(conn) -> list[str]:
    """Tenants being provisioned right now. Works on a read-only connection too."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tenants'").fetchone():
        return []
    return [r[0] for r in conn.execute("SELECT name FROM tenants WHERE status='PROVISIONING'")]


def _update(conn, name: str, **fields) -> None:
    fields["updated_at"] = state.now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE tenants SET {cols} WHERE name=?", (*fields.values(), name))
    conn.commit()


# ── Checks ──────────────────────────────────────────────────────────────────
def validate(name: str, tenant: str, region: str, wave: int) -> None:
    """Strict input checks. These values reach Kubernetes and inventory.yaml."""
    if not NAME_RE.fullmatch(name or "") or name in RESERVED_NAMES or name.startswith("kube-"):
        raise TenantError(f"invalid silo name {name!r}: 1-40 chars, lowercase letters, "
                          "digits and '-', not reserved")
    if not TENANT_RE.fullmatch(tenant or ""):
        raise TenantError(f"invalid tenant name {tenant!r}: 1-64 chars, letters, digits, "
                          "spaces and . , & ' -")
    if region not in SUPPORTED_REGIONS:
        raise TenantError(f"unsupported region {region!r}; supported: "
                          f"{', '.join(sorted(SUPPORTED_REGIONS))}")
    if not 1 <= wave <= 99:
        raise TenantError(f"invalid wave {wave}: expected 1-99")


def _namespace(name: str) -> dict | None:
    try:
        return json.loads(kubectl("get", "namespace", name, "-o", "json"))
    except KubeError as e:
        if "NotFound" in str(e):
            return None
        raise


def _ours(ns: dict, name: str) -> bool:
    labels = ns.get("metadata", {}).get("labels", {})
    return labels.get(MANAGED_BY[0]) == MANAGED_BY[1] and labels.get("platform/tenant") == name


def _fleet_version(conn, silos: list[Silo], requested: str | None) -> tuple[str | None, str | None]:
    """(version, problem). A new tenant joins at the version every existing silo runs."""
    if not silos:
        if not requested:
            return None, "this is the first silo: pass --version"
        try:
            return planner.validate_version(requested), None
        except ValueError as e:
            return None, str(e)
    recs = {s.name: state.get(conn, s.name) for s in silos}
    versions = {r["version"] if r else None for r in recs.values()}
    if len(versions) != 1 or None in versions:
        seen = ", ".join(f"{n}={r['version'] if r else '?'}" for n, r in recs.items())
        return None, (f"existing silos are not on one version ({seen}): "
                      "finish or roll back the release first")
    fleet = versions.pop()
    if requested and requested != fleet:
        return None, f"new tenants join at the fleet version {fleet}, not {requested}"
    return fleet, None


def preflight(conn, name: str, tenant: str, region: str, wave: int,
              silos: list[Silo], rec, requested_version: str | None) -> tuple[str | None, list[str]]:
    """Everything that must be true before we touch the cluster. Returns (version, problems)."""
    problems = []
    if (rel := state.open_release(conn)):
        problems.append(f"release #{rel['id']} ({rel['version']}) is open: provision after it "
                        "finishes, so the new silo gets the right version")
    busy = [n for n in in_progress(conn) if n != name]
    if busy:
        problems.append(f"tenant {busy[0]} is still being provisioned: one at a time")

    resuming = rec is not None and rec["status"] in RESUMABLE
    if resuming and (rec["tenant"], rec["region"], rec["wave"]) != (tenant, region, wave):
        problems.append(f"an earlier attempt used tenant={rec['tenant']!r} region={rec['region']} "
                        f"wave={rec['wave']}: re-run with the same values, or clean it up first")
    if any(s.name == name for s in silos) and not resuming:
        problems.append(f"{name} is already in the inventory")

    ns = _namespace(name)
    if ns is not None and not (resuming and _ours(ns, name)):
        problems.append(f"namespace {name} already exists and was not created by this "
                        "provisioning run: refusing to adopt it")

    others = [s for s in silos if s.name != name]
    version, problem = _fleet_version(conn, others, requested_version)
    if problem:
        problems.append(problem)
    elif not deploy.artifact_exists(version):
        problems.append(f"artifact silo-app:{version} not found")
    return version, problems


# ── Steps ───────────────────────────────────────────────────────────────────
def _step_namespace(name: str, wave: int) -> None:
    # JSON built from validated values, never YAML text with substitutions.
    kubectl("apply", "-f", "-", input=json.dumps({
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": name, "labels": {
            "platform/silo": "true", "platform/tenant": name, "platform/wave": str(wave),
            MANAGED_BY[0]: MANAGED_BY[1]}},
    }))
    kubectl("apply", "-n", name, "-f", "-", input=json.dumps({
        "apiVersion": "v1", "kind": "ResourceQuota",
        "metadata": {"name": "silo-budget", "namespace": name},
        "spec": {"hard": QUOTA},
    }))


def _step_secret(name: str) -> bool:
    """Create the DB password once. Returns True if created now."""
    try:
        kubectl("get", "secret", "db-credentials", "-n", name, "-o", "name")
        return False                                   # exists: keep it
    except KubeError as e:
        if "NotFound" not in str(e):
            raise
    # Sent on stdin, not as a command-line argument (arguments are visible in `ps`).
    kubectl("create", "-f", "-", input=json.dumps({
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": "db-credentials", "namespace": name},
        "stringData": {"password": secrets.token_hex(16)},
    }))
    return True


def _step_database(name: str) -> None:
    kubectl("apply", "-n", name, "-f", str(POSTGRES_MANIFEST))
    kubectl("rollout", "status", "-n", name, "deploy/postgres", "--timeout=180s", timeout=210)


# ── Commands ────────────────────────────────────────────────────────────────
def create(conn, name: str, tenant: str, region: str, wave: int | None = None,
           version: str | None = None, who: str | None = None, log: Log = print) -> str:
    """Provision (or resume provisioning) one tenant. Returns its final status."""
    who = who or policy.actor()
    silos = inventory.load_inventory()
    if wave is None:
        wave = max((s.wave for s in silos), default=1)  # new customers join the last wave
    validate(name, tenant, region, wave)

    rec = get(conn, name)
    if rec and rec["status"] == "READY":
        if (rec["tenant"], rec["region"], rec["wave"]) != (tenant, region, wave):
            raise TenantError(f"{name} is already provisioned with different settings")
        log(f"✓ {name} is already provisioned (READY). Nothing to do.")
        return "READY"

    version, problems = preflight(conn, name, tenant, region, wave, silos, rec, version)
    if problems:
        state.audit(conn, "tenant-preflight-fail", name, "; ".join(problems), who=who)
        raise TenantError("preflight failed, nothing was changed:\n  - " + "\n  - ".join(problems))

    resuming = rec is not None and rec["status"] in RESUMABLE
    if resuming:
        _update(conn, name, status="PROVISIONING", version=version, note="")
        state.audit(conn, "tenant-resume", name, f"{tenant} {region} wave {wave} {version}", who=who)
    else:
        conn.execute("INSERT OR REPLACE INTO tenants (name, tenant, region, wave, version, status, "
                     "step, actor, note, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, 'PROVISIONING', NULL, ?, '', ?, ?)",
                     (name, tenant, region, wave, version, who, state.now(), state.now()))
        conn.commit()
        state.audit(conn, "tenant-start", name, f"{tenant} {region} wave {wave} {version}", who=who)

    step = "start"
    try:
        step = "namespace"; _update(conn, name, step=step)
        _step_namespace(name, wave)
        log(f"  ✓ namespace {name} + quota")

        step = "secret"; _update(conn, name, step=step)
        log("  ✓ db secret " + ("created" if _step_secret(name) else "exists (kept)"))

        step = "database"; _update(conn, name, step=step)
        _step_database(name)
        log("  ✓ postgres ready")

        step = "migrations"; _update(conn, name, step=step)
        applied = deploy.run_migrations(name)
        if applied:
            state.audit(conn, "migrate", name, ", ".join(applied), who=who)
        log(f"  ✓ migrations {'applied: ' + ', '.join(applied) if applied else 'up to date'}")

        step = "app"; _update(conn, name, step=step)
        deploy.deploy_app(name, version, region=region)
        log(f"  ✓ app {version} deployed, pods ready")

        step = "smoke"; _update(conn, name, step=step)
        res = deploy.run_smoke(name, version)
        state.record_smoke(conn, name, version, "provision", res.checks, res.error)
        state.audit(conn, "smoke-pass" if res.passed else "smoke-fail", name, res.summary(), who=who)
        if not res.passed:
            raise TenantError(f"smoke gate failed: {res.summary()}")
        log("  ✓ smoke gate passed")

        step = "register"; _update(conn, name, step=step)
        inventory.add_silo(Silo(name, tenant, wave, region))
        state.put(conn, name, version, SiloState.HEALTHY)
        log(f"  ✓ added to inventory (wave {wave}): future releases include {name}")
    except (KubeError, ValueError, TenantError) as e:
        _update(conn, name, status="FAILED", note=f"{step}: {e}"[:500])
        state.audit(conn, "tenant-failed", name, f"{step}: {e}"[:200], who=who)
        raise TenantError(f"failed at step '{step}': {e}\n"
                          f"Fix the cause and re-run the same command (it resumes), or ask "
                          f"an approver to run: shipctl tenant cleanup {name}") from e

    _update(conn, name, status="READY", note="")
    state.audit(conn, "tenant-ready", name, f"{tenant} {region} wave {wave} {version}", who=who)
    return "READY"


def cleanup(conn, name: str, who: str | None = None, log: Log = print) -> None:
    """Delete what a FAILED/abandoned provisioning attempt created. Never a live silo."""
    who = who or policy.actor()
    rec = get(conn, name)
    if rec is None:
        raise TenantError(f"no provisioning record for {name!r}: shipctl only cleans up "
                          "what it created")
    if rec["status"] == "CLEANED_UP":
        log(f"✓ {name} was already cleaned up. Nothing to do.")
        return
    if rec["status"] == "READY" or any(s.name == name for s in inventory.load_inventory()):
        raise TenantError(f"{name} is a live customer silo. Offboarding a customer (deleting "
                          "their data) is not something this command does.")
    # Destructive: a second person signs off (raises policy.Denied).
    policy.check_separation_of_duties(rec["actor"], who)

    ns = _namespace(name)
    if ns is not None:
        if not _ours(ns, name):
            raise TenantError(f"namespace {name} is not labelled as created by shipctl "
                              "provisioning: refusing to delete it")
        state.audit(conn, "tenant-cleanup-start", name, f"started by {rec['actor']}", who=who)
        kubectl("delete", "namespace", name, "--wait=true", "--timeout=170s", timeout=200)
    _update(conn, name, status="CLEANED_UP", note=f"cleaned up by {who}")
    state.audit(conn, "tenant-cleanup", name, f"namespace {name} deleted", who=who)
    log(f"✓ {name}: namespace and everything in it deleted; record kept for audit")
