"""Authorization: who may run which shipctl action (see policy.yaml)."""
import getpass
import os
from pathlib import Path

import yaml

from .inventory import ROOT

POLICY_FILE = ROOT / "policy.yaml"


class Denied(Exception):
    pass


def actor() -> str:
    """Who is running this command.

    SHIPCTL_ACTOR exists ONLY to simulate teammates locally. A real deployment
    must take identity from a verified token (SSO/OIDC), not an env var.
    """
    return os.environ.get("SHIPCTL_ACTOR") or getpass.getuser()


def load_policy(path: Path = POLICY_FILE) -> dict:
    return yaml.safe_load(path.read_text())


def authorize(action: str, who: str | None = None, policy: dict | None = None) -> None:
    """Raise Denied unless `who` holds the role required for `action`. Default deny."""
    policy = policy or load_policy()
    who = who or actor()
    role = policy.get("permissions", {}).get(action)
    if role is None:
        raise Denied(f"action '{action}' is not in the policy (default deny)")
    if who not in policy.get("roles", {}).get(role, []):
        raise Denied(f"'{who}' may not {action}: requires role '{role}'")


def check_separation_of_duties(release_actor: str, who: str | None = None,
                               policy: dict | None = None) -> None:
    policy = policy or load_policy()
    who = who or actor()
    if policy.get("separation_of_duties") and who == release_actor:
        raise Denied(f"'{who}' started this release and may not approve it "
                     "(separation of duties). Ask another approver.")
