"""Contract tests for the MCP server, over real stdio, exactly as an agent connects.

Asserts the security contract: only read-only tools, nothing that can change
production, and input validation on every argument. No cluster needed.
"""
import asyncio
import json
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_TOOLS = {"get_silo_status", "get_audit_log", "plan_rollout", "explain_failure"}
FORBIDDEN_WORDS = ("deploy", "approve", "rollback", "delete", "exec", "apply", "write", "set_")


async def _session(fn):
    params = StdioServerParameters(command=sys.executable, args=["-m", "shipctl.mcp_server"],
                                   cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


def run(fn):
    return asyncio.run(_session(fn))


def test_exposes_exactly_the_read_only_tools():
    tools = run(lambda s: s.list_tools()).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for t in tools:
        assert t.annotations and t.annotations.read_only_hint is True, t.name
        assert t.annotations.destructive_hint is False, t.name
        assert not any(w in t.name for w in FORBIDDEN_WORDS), t.name


def test_plan_rollout_rejects_yaml_injection():
    res = run(lambda s: s.call_tool("plan_rollout", {"version": "v1\n  hostNetwork: true"}))
    assert res.is_error
    assert "invalid version" in res.content[0].text


def test_explain_failure_rejects_unknown_silo():
    res = run(lambda s: s.call_tool("explain_failure", {"silo": "kube-system"}))
    assert res.is_error
    assert "unknown silo" in res.content[0].text


def test_audit_log_is_bounded():
    res = run(lambda s: s.call_tool("get_audit_log", {"limit": 10_000}))
    assert not res.is_error
    rows = json.loads(res.content[0].text) if res.content else []
    rows = rows if isinstance(rows, list) else rows.get("result", [])
    assert len(rows) <= 100
