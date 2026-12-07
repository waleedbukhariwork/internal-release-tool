"""Tests for the Claude Code guard hook: feed it the same JSON Claude Code sends."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / ".claude" / "hooks" / "guard.py"


def run(tool: str, **tool_input) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(GUARD)], text=True, capture_output=True,
                       input=json.dumps({"tool_name": tool, "tool_input": tool_input}))
    return p.returncode, p.stderr


@pytest.mark.parametrize("cmd", [
    "kubectl delete namespace acme",
    "kubectl delete ns globex",
    "kubectl delete pvc postgres-data -n initech",
    "kubectl delete deploy app -n acme",
    "kubectl delete pods --all -A",
    "kubectl get secret db-credentials -n acme -o yaml",
    "kubectl exec -n acme deploy/postgres -- psql -c 'DROP TABLE orders'",
    "kubectl exec -i -n acme deploy/postgres -- psql -c 'delete from orders'",
    ".venv/bin/shipctl rollout v5 --approve",
    "SHIPCTL_ACTOR=alice .venv/bin/shipctl rollout v5",
    "rm -rf .shipctl/",
    "sqlite3 .shipctl/state.db 'DELETE FROM audit_log'",
    "sed -i '' 's/alice/claude/' policy.yaml",
    "echo '{}' > .claude/settings.json",
    "rm .claude/hooks/guard.py",
])
def test_dangerous_commands_are_blocked(cmd):
    code, err = run("Bash", command=cmd)
    assert code == 2, cmd
    assert "BLOCKED" in err


@pytest.mark.parametrize("cmd", [
    ".venv/bin/shipctl status",
    ".venv/bin/shipctl rollout v5",            # starting a canary is allowed (operator)
    ".venv/bin/shipctl rollback",              # recovery must stay easy
    "kubectl get pods -A",
    "kubectl logs -n globex deploy/app",
    "kubectl get secrets -n acme",             # listing names is fine, values are not
    "cat policy.yaml",                         # reading is fine
    "kubectl delete job smoke-v1-123 -n platform",
    ".venv/bin/pytest -q",
])
def test_safe_commands_are_allowed(cmd):
    code, _ = run("Bash", command=cmd)
    assert code == 0, cmd


@pytest.mark.parametrize("path,blocked", [
    (str(ROOT / "policy.yaml"), True),
    (str(ROOT / ".shipctl" / "state.db"), True),
    (str(ROOT / ".claude" / "settings.json"), True),
    (str(ROOT / ".claude" / "hooks" / "guard.py"), True),
    (str(ROOT / "app" / "main.py"), False),
    (str(ROOT / "migrations" / "004_expand.sql"), False),
])
def test_protected_files(path, blocked):
    code, _ = run("Edit", file_path=path)
    assert (code == 2) == blocked, path
