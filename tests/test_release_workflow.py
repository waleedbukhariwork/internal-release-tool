"""Guard the release workflow's security properties, so a later edit can't silently weaken them."""
import re
from pathlib import Path

import yaml

WF_TEXT = (Path(__file__).resolve().parent.parent / ".github/workflows/release.yml").read_text()
WF = yaml.safe_load(WF_TEXT)
TRIGGERS = WF.get("on", WF.get(True))     # PyYAML (YAML 1.1) reads the key `on` as True


def test_manual_trigger_only():
    assert set(TRIGGERS) == {"workflow_dispatch"}      # never on push / pull_request


def test_no_default_permissions_and_id_token_only_where_needed():
    assert WF["permissions"] == {}
    for name, job in WF["jobs"].items():
        assert job["permissions"].get("contents") == "read", name
        assert "write" not in {v for k, v in job["permissions"].items()
                               if k not in ("id-token", "attestations")}, name


def test_keyless_auth_no_stored_cloud_keys():
    assert "credentials_json" not in WF_TEXT
    assert not re.search(r"secrets\.\w*(KEY|JSON|CREDENTIAL)", WF_TEXT, re.I)
    auth_steps = [s for j in WF["jobs"].values() for s in j["steps"]
                  if s.get("uses", "").startswith("google-github-actions/auth@")]
    assert len(auth_steps) == 2
    assert all("workload_identity_provider" in s["with"] for s in auth_steps)


def test_user_input_never_pasted_into_scripts():
    # ${{ inputs.x }} inside `run:` is a script-injection hole; inputs go through env.
    for job in WF["jobs"].values():
        for step in job["steps"]:
            assert "inputs." not in step.get("run", ""), step


def test_every_action_is_pinned_to_a_commit_sha():
    # A tag like @v7 can be moved to different code; a 40-character SHA cannot.
    for wf in sorted((Path(__file__).resolve().parent.parent / ".github/workflows").glob("*.yml")):
        for ref in re.findall(r"uses:\s*([^\s#]+)", wf.read_text()):
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), f"{wf.name}: {ref} is not SHA-pinned"


def test_rollout_never_cancelled_and_never_auto_approved():
    assert WF["concurrency"]["cancel-in-progress"] is False
    assert "--approve" not in WF_TEXT.split("jobs:", 1)[1]
    assert WF["jobs"]["canary"]["environment"] == "production"
