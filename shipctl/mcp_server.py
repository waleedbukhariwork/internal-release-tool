"""MCP server: lets a coding agent (e.g. Claude Code) INSPECT releases and PLAN them.

Design (least privilege for agents):
  - Every tool is read-only. There is deliberately no tool to deploy, approve,
    roll back or change policy: those stay with humans, via the shipctl CLI and RBAC.
  - Inputs are validated against the inventory / strict formats before use.
  - Outputs are bounded (log lines, audit rows) so a tool can't flood the context.
  - The agent gets the SAME preflight answer a human gets (shared planner module).

Run (stdio):  .venv/bin/python -m shipctl.mcp_server
"""
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import diagnostics, kube, planner, state
from .inventory import load_inventory

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                            idempotent_hint=True, open_world_hint=False)
MAX_AUDIT_ROWS = 100

server = MCPServer(
    name="shipctl",
    instructions=(
        "Read-only access to multi-silo release state. Use get_silo_status first. "
        "You cannot deploy, approve or roll back: propose the exact shipctl command "
        "and let a human run it."
    ),
)


def _live() -> dict:
    try:
        return kube.read_all()
    except kube.KubeError as e:
        raise ToolError(f"cluster unreachable: {e}") from e


def _db():
    # Check here: connect() is a context manager, so its own error would only fire
    # on `with` entry, outside any try in this function.
    if not state.DB_PATH.exists():
        raise ToolError("no shipctl state yet: a human should run `shipctl status` once")
    return state.connect(readonly=True)


def _known_silo(name: str) -> str:
    names = {s.name for s in load_inventory()}
    if name not in names:
        raise ToolError(f"unknown silo {name!r}; known: {', '.join(sorted(names))}")
    return name


@server.tool(annotations=READ_ONLY)
def get_silo_status() -> dict:
    """Per-silo status: wave, tenant, recorded vs live version, state, drift, plus the latest release."""
    silos = load_inventory()
    live = _live()
    with _db() as db:
        rows = planner.snapshot(db, silos, live)
        rel = state.latest_release(db)
    return {
        "silos": rows,
        "unmanaged_namespaces": sorted(set(live) - {s.name for s in silos}),
        "latest_release": dict(rel) if rel else None,
    }


@server.tool(annotations=READ_ONLY)
def get_audit_log(limit: int = 20, silo: str | None = None) -> list[dict]:
    """Most recent audit entries (who did what, when), newest first. limit is capped at 100."""
    limit = max(1, min(int(limit), MAX_AUDIT_ROWS))
    if silo:
        _known_silo(silo)
    with _db() as db:
        rows = [dict(r) for r in state.recent_audit(db, MAX_AUDIT_ROWS)]
    if silo:
        rows = [r for r in rows if r["silo"] == silo]
    return rows[:limit]


@server.tool(annotations=READ_ONLY)
def plan_rollout(version: str) -> dict:
    """Dry run of `shipctl rollout VERSION`: blockers, preflight problems, wave plan, gates.
    Changes nothing. A human runs the command it returns."""
    try:
        planner.validate_version(version)
    except ValueError as e:
        raise ToolError(str(e)) from e
    silos = load_inventory()
    live = _live()
    with _db() as db:
        return planner.plan(db, silos, live, version)


@server.tool(annotations=READ_ONLY)
def explain_failure(silo: str) -> dict:
    """Evidence for why a silo failed: its recent audit events and the error lines from its app logs."""
    _known_silo(silo)
    with _db() as db:
        rec = state.get(db, silo)
        events = [dict(r) for r in state.recent_audit(db, MAX_AUDIT_ROWS) if r["silo"] == silo][:10]
    errors = diagnostics.log_error_lines(silo)
    return {
        "silo": silo,
        "state": dict(rec) if rec else None,
        "recent_events": events,
        "log_error_lines": errors,
        "note": "Evidence only. Confirm the root cause before acting; a human runs any fix.",
    }


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
