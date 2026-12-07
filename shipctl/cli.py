"""shipctl command-line interface."""
import json
from itertools import groupby

import typer
from rich.console import Console
from rich.table import Table

from . import deploy, kube, planner, policy, state
from .inventory import load_inventory
from .planner import HEALTH_STATES, IN_FLIGHT, observe
from .state import SiloState

app = typer.Typer(help="Release orchestration for isolated customer silos.", no_args_is_help=True)
console = Console()

STATE_STYLE = {
    "HEALTHY": "green", "DEGRADED": "yellow", "MISSING": "red",
    "FAILED": "red", "ROLLED_BACK": "magenta",
    "DEPLOYING": "cyan", "VERIFYING": "cyan", "PENDING": "white", "ROLLING_BACK": "magenta",
}


def require(action: str) -> None:
    """Authorize or exit. Denials are audited too: attempts matter, not just successes."""
    try:
        policy.authorize(action)
    except policy.Denied as e:
        with state.connect() as db:
            state.audit(db, "denied", None, f"{action}: {e}")
        console.print(f"[red]⛔ Permission denied:[/] {e}")
        raise typer.Exit(3)


def fmt_audit(a) -> str:
    ts = a["ts"].replace("T", " ")[:19]
    return f"{ts}  {a['actor'][:10]:<10} {a['action']:<13} {a['silo'] or '':<8} {a['detail']}"


@app.command()
def status(as_json: bool = typer.Option(False, "--json", help="Machine-readable output")):
    """Show every silo: wave, recorded vs live version, health, drift."""
    silos = load_inventory()
    try:
        live = kube.read_all()
    except kube.KubeError as e:
        console.print(f"[red]Cannot read cluster:[/] {e}")
        raise typer.Exit(2)

    with state.connect() as db:
        for s in silos:
            ls = live.get(s.name)
            observed = observe(ls)
            live_version = ls.app_version if ls else None
            rec = state.get(db, s.name)

            if rec is None:
                # First time we see this silo: adopt what's running as the baseline.
                state.put(db, s.name, live_version, observed)
                state.audit(db, "adopt", s.name, f"baseline {live_version or '-'} {observed.value}")
            elif rec["state"] in HEALTH_STATES and rec["state"] != observed.value:
                # Health changed. Record only CHANGES so the audit log stays meaningful.
                # (Release states like FAILED are owned by rollout, not overwritten here.)
                state.put(db, s.name, rec["version"], observed)
                state.audit(db, "health-change", s.name, f"{rec['state']} -> {observed.value}")

        rows = planner.snapshot(db, silos, live)

        recent = [dict(r) for r in state.recent_audit(db, 5)]
        rel = state.latest_release(db)
        rel = dict(rel) if rel else None

    # Silos running in the cluster that are NOT in the inventory = unmanaged.
    unknown = sorted(set(live) - {s.name for s in silos})

    if as_json:
        print(json.dumps({"silos": rows, "unmanaged": unknown}, indent=2))
        return

    t = Table(title="Silo status", title_justify="left")
    for col in ("WAVE", "SILO", "TENANT", "RECORDED", "LIVE", "STATE", "DRIFT"):
        t.add_column(col)
    for r in rows:
        st = r["state"]
        t.add_row(
            str(r["wave"]), r["silo"], r["tenant"],
            r["recorded_version"] or "-", r["live_version"] or "-",
            f"[{STATE_STYLE.get(st, 'white')}]{st}[/]",
            "[red]YES[/]" if r["drift"] else "no",
        )
    console.print(t)
    if rel:
        console.print(f"Release #{rel['id']} {rel['version']}: [bold]{rel['status']}[/] "
                      f"{('(' + rel['note'] + ')') if rel['note'] else ''}")
    if unknown:
        console.print(f"[yellow]⚠ Unmanaged silos (in cluster, not in inventory):[/] {', '.join(unknown)}")
    if any(r["drift"] for r in rows):
        console.print("[red]⚠ Drift: live version differs from what shipctl recorded. Someone changed it by hand?[/]")

    console.print("\n[bold]Recent audit log[/]")
    for a in recent:
        console.print("  " + fmt_audit(a))


# ── Rollout ─────────────────────────────────────────────────────────────────
def _deploy_one(db, silo: str, version: str, release_id: int) -> bool:
    """migrate → deploy → smoke gate for ONE silo. Every step saved + audited."""
    rec = state.get(db, silo)
    prev = rec["version"] if rec and rec["state"] not in IN_FLIGHT else (rec["previous_version"] if rec else None)
    console.print(f"  [bold]{silo}[/]  {prev} → {version}")
    state.put(db, silo, version, SiloState.DEPLOYING, previous_version=prev)
    state.audit(db, "deploy-start", silo, f"{prev} -> {version}")

    try:
        applied = deploy.run_migrations(silo)
        if applied:
            state.audit(db, "migrate", silo, ", ".join(applied))
        console.print(f"    ✓ migrations {'applied: ' + ', '.join(applied) if applied else 'up to date'}")
        deploy.deploy_app(silo, version)
        console.print("    ✓ deployed, pods ready")
    except kube.KubeError as e:
        state.put(db, silo, version, SiloState.FAILED)
        state.audit(db, "deploy-failed", silo, str(e)[:200])
        console.print(f"    [red]✗ deploy failed:[/] {e}")
        return False

    state.put(db, silo, version, SiloState.VERIFYING)
    res = deploy.run_smoke(silo, version)
    state.record_smoke(db, silo, version, "rollout", res.checks, res.error, release_id)
    for c in res.checks:
        mark = "[green]✓[/]" if c["pass"] else "[red]✗[/]"
        console.print(f"      {mark} smoke: {c['check']:<20} {c['ms']}ms  "
                      f"{'' if c['pass'] else c['detail']}")
    state.audit(db, "smoke-pass" if res.passed else "smoke-fail", silo, res.summary())
    if not res.passed:
        state.put(db, silo, version, SiloState.FAILED)
        console.print(f"    [red]✗ GATE FAILED:[/] {res.summary()}")
        return False

    state.put(db, silo, version, SiloState.HEALTHY)
    console.print("    [green]✓ GATE PASSED → HEALTHY[/]")
    return True


@app.command()
def rollout(
    version: str,
    approve: bool = typer.Option(False, "--approve",
                                 help="Approve promotion beyond the canary wave."),
):
    """Staged rollout: preflight → canary wave → approval → remaining waves, gated by smoke tests.

    Safe to re-run: silos already HEALTHY on VERSION are skipped (resume).
    """
    try:
        planner.validate_version(version)
    except ValueError as e:
        console.print(f"[red]✗ {e}[/]")
        raise typer.Exit(1)
    require("rollout")
    if approve:
        require("approve")
    silos = load_inventory()

    def done(rec, live_v):
        return planner.is_done(rec, live_v, version)

    with state.connect() as db:
        rel = state.open_release(db)
        blocker = planner.release_blocker(db, silos, version)
        if blocker:
            console.print(f"[red]✗ {blocker}[/]")
            raise typer.Exit(1)

        # ── Preflight ──
        console.rule(f"[bold]Preflight: {version}")
        try:
            live = kube.read_all()
        except kube.KubeError as e:
            console.print(f"[red]✗ cluster unreachable:[/] {e}")
            raise typer.Exit(2)

        # Same checks the MCP plan_rollout tool reports (shared, so they can't diverge).
        problems = planner.preflight(db, silos, live, version)

        if problems:
            for p in problems:
                console.print(f"  [red]✗ {p}[/]")
            state.audit(db, "preflight-fail", None, "; ".join(problems))
            console.print("[red]Preflight failed. Nothing was changed.[/]")
            raise typer.Exit(1)
        console.print("  ✓ cluster reachable  ✓ all silos healthy  ✓ no drift  ✓ no other release"
                      "  ✓ migrations rollback-safe")

        if not rel and all(done(state.get(db, s.name),
                                live[s.name].app_version if s.name in live else None)
                           for s in silos):
            console.print(f"[green]✓ All silos already run {version}. Nothing to do.[/]")
            return

        if rel:
            rid = rel["id"]
            state.set_release(db, rid, "RUNNING")
            state.audit(db, "release-resume", None, f"#{rid} {version}")
        else:
            try:
                rid = state.start_release(db, version)
            except state.ReleaseLocked as e:
                # Lost a race: someone opened a release between our check and now.
                state.audit(db, "release-locked", None, f"{version}: {e}")
                console.print(f"[red]✗ {e}. Only one release at a time. Nothing was changed.[/]")
                raise typer.Exit(1)
            state.audit(db, "release-start", None, f"#{rid} {version}")

        # ── Waves ──
        waves = [(w, list(g)) for w, g in groupby(silos, key=lambda s: s.wave)]
        first_wave = waves[0][0]
        for wave_no, wave_silos in waves:
            pending = [s for s in wave_silos
                       if not done(state.get(db, s.name),
                                   live[s.name].app_version if s.name in live else None)]
            label = "canary" if wave_no == first_wave else f"wave {wave_no}"
            console.rule(f"Wave {wave_no} ({label}): {', '.join(s.name for s in wave_silos)}")
            if not pending:
                console.print("  ✓ already on this version (skipped)")
                continue

            if wave_no != first_wave:
                if not approve:
                    state.set_release(db, rid, "AWAITING_APPROVAL", f"before wave {wave_no}")
                    state.audit(db, "await-approval", None, f"#{rid} before wave {wave_no}")
                    console.print(f"[yellow]⏸ Approval gate.[/] The canary is healthy. To promote to the remaining waves:\n"
                                  f"    shipctl rollout {version} --approve")
                    raise typer.Exit(0)
                try:
                    policy.check_separation_of_duties(state.get_release(db, rid)["actor"])
                except policy.Denied as e:
                    state.audit(db, "denied", None, f"approve #{rid}: {e}")
                    state.set_release(db, rid, "AWAITING_APPROVAL", f"before wave {wave_no}")
                    console.print(f"[red]⛔ {e}[/]")
                    raise typer.Exit(3)
                state.audit(db, "approve", None, f"#{rid} wave {wave_no}")

            for s in pending:
                if state.release_status(db, rid) == "PAUSED":
                    console.print(f"[yellow]⏸ Release paused. Resume with: shipctl rollout {version}[/]")
                    raise typer.Exit(0)
                if not _deploy_one(db, s.name, version, rid):
                    untouched = [x.name for x in silos if x.wave > wave_no] + \
                                [x.name for x in pending[pending.index(s) + 1:]]
                    state.set_release(db, rid, "HALTED", f"{s.name} failed")
                    state.audit(db, "release-halt", s.name,
                                f"#{rid} halted; untouched: {', '.join(untouched) or 'none'}")
                    console.rule("[red]HALTED")
                    console.print(f"[red]⛔ Rollout halted at {s.name}.[/] Untouched silos: "
                                  f"{', '.join(untouched) or 'none'} (blast radius contained).")
                    raise typer.Exit(1)

        state.set_release(db, rid, "SUCCEEDED")
        state.audit(db, "release-done", None, f"#{rid} {version}")
        console.rule(f"[green]Release #{rid} {version} SUCCEEDED on all silos")


@app.command()
def rollback(
    all_silos: bool = typer.Option(False, "--all",
        help="Also roll back silos where this release SUCCEEDED (full release revert)."),
):
    """Roll back the halted release: re-deploy each silo's recorded previous version, then re-verify.

    Default: only FAILED silos. Database migrations are NOT reversed: they are
    expand-only (backward compatible), so the previous app version still works.
    """
    require("rollback")
    with state.connect() as db:
        rel = state.open_release(db)
        if not rel:
            console.print("No open release to roll back.")
            raise typer.Exit(1)
        version = rel["version"]
        targets = []
        for s in load_inventory():
            rec = state.get(db, s.name)
            if not rec or rec["version"] != version:
                continue                       # never touched by this release
            if rec["state"] == "FAILED" or (rec["state"] in IN_FLIGHT) or all_silos:
                targets.append((s.name, rec["previous_version"]))

        if not targets:
            console.print("Nothing to roll back.")
            raise typer.Exit(0)

        console.rule(f"[magenta]Rollback release #{rel['id']} ({version})")
        state.audit(db, "rollback-start", None,
                    f"#{rel['id']} {version}: " + ", ".join(f"{n}->{p}" for n, p in targets))
        all_ok = True
        for silo, prev in targets:
            if not prev:
                console.print(f"  [red]✗ {silo}: no recorded previous version. Manual recovery needed.[/]")
                state.audit(db, "rollback-fail", silo, "no previous_version")
                all_ok = False
                continue
            console.print(f"  [bold]{silo}[/]  {version} → {prev}")
            state.put(db, silo, prev, SiloState.ROLLING_BACK)
            try:
                deploy.deploy_app(silo, prev)
                console.print("    ✓ previous version deployed, pods ready")
            except kube.KubeError as e:
                state.put(db, silo, prev, SiloState.FAILED)
                state.audit(db, "rollback-fail", silo, str(e)[:200])
                console.print(f"    [red]✗ rollback deploy failed:[/] {e}")
                all_ok = False
                continue
            # A rollback isn't done until it's VERIFIED.
            res = deploy.run_smoke(silo, prev)
            state.record_smoke(db, silo, prev, "rollback", res.checks, res.error, rel["id"])
            if res.passed:
                state.put(db, silo, prev, SiloState.ROLLED_BACK)
                state.audit(db, "rollback-done", silo, f"{version} -> {prev}, smoke passed")
                console.print(f"    [green]✓ smoke passed on {prev} → ROLLED_BACK (serving customers)[/]")
            else:
                state.put(db, silo, prev, SiloState.FAILED)
                state.audit(db, "rollback-fail", silo, f"smoke on {prev}: {res.summary()}")
                console.print(f"    [red]✗ smoke failed after rollback: {res.summary()}. ESCALATE.[/]")
                all_ok = False

        if all_ok:
            state.set_release(db, rel["id"], "ROLLED_BACK",
                              "full revert" if all_silos else "failed silos reverted")
            state.audit(db, "release-rolled-back", None, f"#{rel['id']} {version}")
            console.rule("[magenta]Rollback complete. Release closed")
        else:
            console.rule("[red]Rollback INCOMPLETE. Release stays HALTED, escalate")
            raise typer.Exit(1)


@app.command()
def verify(silo: str):
    """Re-run the smoke-test gate on one silo (e.g. after fixing a flaky test)."""
    require("verify")
    with state.connect() as db:
        rec = state.get(db, silo)
        if not rec:
            console.print(f"Unknown silo {silo}")
            raise typer.Exit(1)
        version = rec["version"]
        console.print(f"Re-verifying {silo} on {version}...")
        state.put(db, silo, version, SiloState.VERIFYING)
        res = deploy.run_smoke(silo, version)
        open_rel = state.open_release(db)
        state.record_smoke(db, silo, version, "verify", res.checks, res.error,
                           open_rel["id"] if open_rel else None)
        for c in res.checks:
            mark = "[green]✓[/]" if c["pass"] else "[red]✗[/]"
            console.print(f"  {mark} {c['check']:<20} {c['ms']}ms (attempts: {c.get('attempts', 1)}) "
                          f"{'' if c['pass'] else c['detail']}")
        new = SiloState.HEALTHY if res.passed else SiloState.FAILED
        state.put(db, silo, version, new)
        state.audit(db, "re-verify", silo, f"{new.value}: {res.summary()}")
        console.print(f"→ {silo} is [bold]{new.value}[/]")
        raise typer.Exit(0 if res.passed else 1)


@app.command()
def pause():
    """Pause the running release before its next silo (resume by re-running rollout)."""
    require("pause")
    with state.connect() as db:
        rel = state.open_release(db)
        if not rel or rel["status"] != "RUNNING":
            console.print("No running release to pause.")
            raise typer.Exit(1)
        state.set_release(db, rel["id"], "PAUSED", "paused by operator")
        state.audit(db, "pause", None, f"#{rel['id']} {rel['version']}")
        console.print(f"⏸ Release #{rel['id']} will pause before the next silo.")


@app.command()
def audit(limit: int = 20):
    """Show the audit log (who did what, when)."""
    with state.connect() as db:
        for a in reversed(state.recent_audit(db, limit)):
            console.print(fmt_audit(a))


# ── Dashboard accounts ───────────────────────────────────────────────────────
user_app = typer.Typer(help="Manage dashboard sign-in accounts (identity only; "
                            "permissions come from the RBAC policy).")
app.add_typer(user_app, name="user")


@user_app.command("add")
def user_add(username: str):
    """Create a user or reset their password (prompted, never passed as an argument)."""
    from getpass import getpass

    from . import auth
    pw = getpass(f"New password for {username} (min {auth.MIN_PASSWORD_LEN} chars): ")
    if pw != getpass("Repeat password: "):
        console.print("[red]Passwords do not match.[/]")
        raise typer.Exit(1)
    with state.connect() as db:
        try:
            auth.add_user(db, username, pw)
        except auth.AuthError as e:
            console.print(f"[red]✗ {e}[/]")
            raise typer.Exit(1)
        state.audit(db, "user-add", None, username)
    roles = [r for r, m in policy.load_policy().get("roles", {}).items() if username in m]
    console.print(f"✓ {username} can sign in. Roles: {', '.join(roles) or 'none (read-only)'}")


@user_app.command("disable")
def user_disable(username: str):
    """Disable a user and end all their sessions."""
    from . import auth
    with state.connect() as db:
        auth.disable_user(db, username)
        state.audit(db, "user-disable", None, username)
    console.print(f"✓ {username} disabled; sessions revoked.")


@user_app.command("list")
def user_list():
    """List dashboard accounts and their roles."""
    from . import auth
    pol = policy.load_policy().get("roles", {})
    with state.connect() as db:
        auth.ensure_schema(db)
        for u in db.execute("SELECT username, disabled, created_at FROM users ORDER BY username"):
            roles = [r for r, m in pol.items() if u["username"] in m]
            console.print(f"{u['username']:<20} {'DISABLED' if u['disabled'] else 'active':<9} "
                          f"roles: {', '.join(roles) or '-'}")


# ── Tenant lifecycle ─────────────────────────────────────────────────────────
tenant_app = typer.Typer(help="Tenant lifecycle: provision a new customer silo, list, "
                              "clean up a failed attempt.")
app.add_typer(tenant_app, name="tenant")


@tenant_app.command("create")
def tenant_create(
    name: str = typer.Argument(..., help="Silo id = Kubernetes namespace, e.g. 'umbrella'"),
    tenant: str = typer.Option(..., "--tenant", help="Customer display name, e.g. 'Umbrella Ltd'"),
    region: str = typer.Option(..., "--region", help="Customer region: us, uk or eu"),
    wave: int | None = typer.Option(None, "--wave", help="Rollout wave (default: the last wave)"),
    version: str | None = typer.Option(None, "--version",
                                       help="Only for the very first silo; otherwise the fleet version is used"),
):
    """Provision a new customer silo: namespace, DB, migrations, app, smoke gate, then inventory.

    Safe to re-run: a failed attempt resumes where it stopped.
    """
    from . import tenants
    require("provision")
    console.rule(f"[bold]Provision tenant: {name}")
    with state.connect() as db:
        try:
            tenants.create(db, name, tenant, region, wave, version, log=console.print)
        except tenants.TenantError as e:
            console.print(f"[red]✗ {e}[/]")
            raise typer.Exit(1)
    console.rule(f"[green]{name} is READY")


@tenant_app.command("list")
def tenant_list():
    """Provisioning records: status, last step, who started it."""
    from . import tenants
    with state.connect() as db:
        rows = tenants.list_all(db)
    if not rows:
        console.print("No tenants provisioned by shipctl yet.")
        return
    t = Table(title="Provisioned tenants", title_justify="left")
    for col in ("NAME", "TENANT", "REGION", "WAVE", "VERSION", "STATUS", "STEP", "BY", "NOTE"):
        t.add_column(col)
    for r in rows:
        st = r["status"]
        colour = {"READY": "green", "FAILED": "red", "PROVISIONING": "cyan"}.get(st, "white")
        t.add_row(r["name"], r["tenant"], r["region"], str(r["wave"]), r["version"],
                  f"[{colour}]{st}[/]", r["step"] or "-", r["actor"], r["note"] or "")
    console.print(t)


@tenant_app.command("cleanup")
def tenant_cleanup(
    name: str,
    yes: bool = typer.Option(False, "--yes", help="Skip the type-the-name confirmation"),
):
    """Delete a FAILED provisioning attempt (approvers only; not the person who started it).

    Refuses live silos: it never deletes a customer who is in the inventory.
    """
    from . import tenants
    require("deprovision")
    if not yes and typer.prompt(f"This deletes namespace {name} and its data. "
                                "Type the name to confirm") != name:
        console.print("Not confirmed. Nothing was changed.")
        raise typer.Exit(1)
    with state.connect() as db:
        try:
            tenants.cleanup(db, name, log=console.print)
        except policy.Denied as e:
            state.audit(db, "denied", name, f"tenant cleanup: {e}")
            console.print(f"[red]⛔ {e}[/]")
            raise typer.Exit(3)
        except (tenants.TenantError, kube.KubeError) as e:
            console.print(f"[red]✗ {e}[/]")
            raise typer.Exit(1)


if __name__ == "__main__":
    app()
