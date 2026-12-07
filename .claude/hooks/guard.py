#!/usr/bin/env python3
"""Claude Code PreToolUse guard for this repository.

Reads the hook payload (JSON) on stdin. Exit 0 = allow. Exit 2 = BLOCK, and the
reason on stderr is shown to Claude so it can choose a safer path.

This is ONE layer of defence. It catches mistakes and obvious misuse; it is not a
sandbox. The real boundaries are least-privileged credentials, RBAC in shipctl, and
human approval. (A determined agent could obfuscate a command; the agent's
credentials must not allow the damage in the first place.)
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def silo_names() -> set[str]:
    try:
        return set(re.findall(r"^\s*-\s*name:\s*(\S+)", (ROOT / "inventory.yaml").read_text(), re.M))
    except OSError:
        return set()


# Files the agent must never change: its own guardrails, permissions, and the audit trail.
PROTECTED_FILES = [
    (re.compile(r"(^|/)policy\.yaml$"), "policy.yaml defines who may approve releases"),
    (re.compile(r"(^|/)\.shipctl/"), "the state store holds the audit log"),
    (re.compile(r"(^|/)\.claude/(settings(\.local)?\.json|hooks/)"), "these are the agent's own guardrails"),
]
# Same files, as they appear inside a shell command (no anchors: paths sit mid-command).
PROTECTED_IN_SHELL = [
    (re.compile(r"\bpolicy\.yaml\b"), "policy.yaml defines who may approve releases"),
    (re.compile(r"\.shipctl\b"), "the state store holds the audit log"),
    (re.compile(r"\.claude/(settings(\.local)?\.json|hooks)\b"), "these are the agent's own guardrails"),
]
# Conservative on purpose: `cp policy.yaml /tmp` is also blocked. False positives are
# cheap (ask a human); false negatives are not.
WRITE_VERBS = re.compile(r"(\bsed\s+-i|\btee\b|\bmv\b|\brm\b|\bcp\b|\btruncate\b|\bsqlite3\b|\bchmod\b|>)")

DESTRUCTIVE_SQL = re.compile(r"\b(DROP\s+(TABLE|DATABASE|SCHEMA|COLUMN)|TRUNCATE\b|DELETE\s+FROM)\b", re.I)


def check_bash(cmd: str) -> str | None:
    silos = silo_names()

    if re.search(r"\bSHIPCTL_ACTOR\s*=", cmd):
        return ("Setting SHIPCTL_ACTOR impersonates another person (identity spoofing). "
                "Run shipctl as yourself; ask a human if someone else must act.")

    if re.search(r"\bshipctl\b.*--approve\b", cmd):
        return ("Approving a release is a human decision (separation of duties). "
                "Tell the user the canary result and ask them to run the approval.")

    if re.search(r"\bkubectl\b.*\bdelete\b", cmd):
        targets = re.search(r"\bdelete\s+(ns|namespaces?|pvc|pv|persistentvolumeclaims?|secrets?)\b", cmd)
        in_silo = any(re.search(rf"(-n\s*|--namespace[= ]){re.escape(s)}\b", cmd) for s in silos)
        if targets or in_silo or "--all" in cmd:
            return ("Deleting customer namespaces, volumes, secrets or anything inside a silo "
                    "can destroy tenant data. Use shipctl (rollback/pause) or ask a human.")

    if re.search(r"\bkubectl\b.*\bget\s+secrets?\b", cmd) and re.search(r"-o\s*(yaml|json|jsonpath)", cmd):
        return "Reading secret values is not allowed. Secrets stay with the workloads that use them."

    if re.search(r"\b(psql|kubectl\s+exec)\b", cmd) and DESTRUCTIVE_SQL.search(cmd):
        return ("Destructive SQL against a tenant database. Schema changes go through "
                "migrations/ (expand/contract, linted by shipctl preflight).")

    for pattern, why in PROTECTED_IN_SHELL:
        if pattern.search(cmd) and WRITE_VERBS.search(cmd):
            return f"Modifying protected file ({why}). A human must make this change."
    return None


def check_file_write(path: str) -> str | None:
    rel = path.replace(str(ROOT) + "/", "")
    for pattern, why in PROTECTED_FILES:
        if pattern.search(rel):
            return f"{rel} is protected: {why}. A human must make this change."
    return None


def main() -> int:
    payload = json.load(sys.stdin)
    tool, args = payload.get("tool_name", ""), payload.get("tool_input", {}) or {}
    if tool == "Bash":
        reason = check_bash(args.get("command", ""))
    elif tool in ("Edit", "Write", "NotebookEdit"):
        reason = check_file_write(args.get("file_path", "") or args.get("notebook_path", ""))
    else:
        reason = None
    if reason:
        print(f"BLOCKED by repo guard: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
