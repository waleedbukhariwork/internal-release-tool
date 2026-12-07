"""Read-only release logic shared by the CLI and the MCP server.

One implementation of "is it safe to release?", so a human running `shipctl rollout`
and an agent calling `plan_rollout` can never get different answers.
Nothing in this module changes the cluster or the state store.
"""
import re
from itertools import groupby

from . import deploy, kube, state
from .inventory import Silo
from .state import SiloState

# Versions are pasted into Kubernetes manifests, so they must be strictly validated:
# a value like "v1\n  hostNetwork: true" would otherwise inject YAML.
VERSION_RE = re.compile(r"^v\d{1,4}(\.\d{1,4}){0,2}$")

IN_FLIGHT = {SiloState.DEPLOYING.value, SiloState.VERIFYING.value, SiloState.ROLLING_BACK.value}
HEALTH_STATES = {SiloState.HEALTHY.value, SiloState.DEGRADED.value, SiloState.MISSING.value}


def validate_version(version: str) -> str:
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid version {version!r}: expected e.g. v4, v4.1 or v4.1.2")
    return version


def observe(live: kube.LiveSilo | None) -> SiloState:
    if live is None or live.app_version is None:
        return SiloState.MISSING
    if live.app_ready and live.db_ready:
        return SiloState.HEALTHY
    return SiloState.DEGRADED


def is_done(rec, live_version: str | None, version: str) -> bool:
    return bool(rec and rec["version"] == version and rec["state"] == "HEALTHY"
                and live_version == version)


def release_blocker(db, silos: list[Silo], version: str) -> str | None:
    """Why a release of `version` may not start/resume right now (None = OK)."""
    from .tenants import in_progress   # local import: tenants imports this module
    if (busy := in_progress(db)):
        return (f"Tenant {busy[0]} is being provisioned. Let it finish (or re-run / clean "
                "it up) before releasing, so the new silo isn't left on an old version.")
    rel = state.open_release(db)
    if rel and rel["version"] != version:
        status = rel["status"].replace("_", " ").lower()
        return (f"Release #{rel['id']} ({rel['version']}) is still {status}. "
                "Only one release at a time. Finish or roll it back first.")
    if rel and rel["status"] == "HALTED":
        failed = [s.name for s in silos if (r := state.get(db, s.name)) and r["state"] == "FAILED"]
        if failed:
            return (f"Release #{rel['id']} is HALTED ({rel['note']}). Failed silos: "
                    f"{', '.join(failed)}. Re-verify (shipctl verify <silo>) or roll back.")
    return None


def preflight(db, silos: list[Silo], live: dict, version: str) -> list[str]:
    """Health, drift and migration-safety problems that block a release."""
    problems = []
    for s in silos:
        ls, rec = live.get(s.name), state.get(db, s.name)
        live_v = ls.app_version if ls else None
        if is_done(rec, live_v, version) or (rec and rec["state"] in IN_FLIGHT):
            continue   # finished already, or interrupted mid-step (redeploy is idempotent)
        if observe(ls) != SiloState.HEALTHY:
            problems.append(f"{s.name}: not healthy ({observe(ls).value})")
        elif rec and rec["version"] != live_v:
            problems.append(f"{s.name}: drift (recorded {rec['version']}, live {live_v})")
    pending = [s for s in silos if not is_done(state.get(db, s.name),
                                               live[s.name].app_version if s.name in live else None,
                                               version)]
    if pending and not deploy.artifact_exists(version):
        problems.append(f"artifact silo-app:{version} not found: build it first "
                        f"(scripts/build.sh {version})")
    problems += deploy.lint_migrations(
        {s.name: (r["version"] if (r := state.get(db, s.name)) else None) for s in silos})
    return problems


def snapshot(db, silos: list[Silo], live: dict) -> list[dict]:
    """Per-silo view: recorded vs live version, state, drift. Read-only."""
    rows = []
    for s in silos:
        ls, rec = live.get(s.name), state.get(db, s.name)
        live_v = ls.app_version if ls else None
        recorded = rec["version"] if rec else None
        rows.append({
            "silo": s.name, "tenant": s.tenant, "wave": s.wave, "region": s.region,
            "recorded_version": recorded, "live_version": live_v,
            "state": rec["state"] if rec else observe(ls).value,
            "observed_health": observe(ls).value,
            "drift": bool(recorded and live_v and recorded != live_v),
            "updated_at": rec["updated_at"] if rec else None,
        })
    return rows


def plan(db, silos: list[Silo], live: dict, version: str) -> dict:
    """What `shipctl rollout VERSION` would do, without doing it."""
    validate_version(version)
    blocker = release_blocker(db, silos, version)
    problems = preflight(db, silos, live, version)
    waves = []
    for wave_no, group in groupby(silos, key=lambda s: s.wave):
        items = []
        for s in group:
            rec = state.get(db, s.name)
            live_v = live[s.name].app_version if s.name in live else None
            items.append({"silo": s.name, "from": live_v, "to": version,
                          "action": "skip (already done)" if is_done(rec, live_v, version)
                                    else "deploy + smoke gate"})
        waves.append({"wave": wave_no, "silos": items})
    first = waves[0]["wave"] if waves else None
    return {
        "version": version,
        "can_start": blocker is None and not problems,
        "blocker": blocker,
        "preflight_problems": problems,
        "waves": waves,
        "gates": ["Smoke tests after every silo; a failure halts the release",
                  f"Human approval after the canary (wave {first}), by an approver who "
                  "did not start the release"],
        "human_next_step": f"shipctl rollout {version}",
    }
