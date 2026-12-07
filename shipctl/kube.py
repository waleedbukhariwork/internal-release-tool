"""Read live state from Kubernetes (via kubectl, using your current credentials)."""
import json
import subprocess
from dataclasses import dataclass


class KubeError(RuntimeError):
    pass


def kubectl(*args: str, timeout: int = 60, input: str | None = None) -> str:
    try:
        out = subprocess.run(
            ["kubectl", "--request-timeout=30s", *args],
            capture_output=True, text=True, timeout=timeout, input=input,
        )
    except subprocess.TimeoutExpired:
        raise KubeError(f"kubectl {' '.join(args)}: timed out")
    if out.returncode != 0:
        raise KubeError(out.stderr.strip() or f"kubectl {' '.join(args)} failed")
    return out.stdout


@dataclass
class LiveSilo:
    app_version: str | None      # image tag of the app, e.g. "v1"
    app_ready: bool
    db_ready: bool


def rollout_complete(d: dict) -> bool:
    """Same rule `kubectl rollout status` uses, plus 'at least one replica'.

    Bugs this prevents:
      - scaled to 0  -> "0 of 0 ready" must NOT count as healthy
      - stuck update -> old pod still serving but new version can't start
    """
    want = d["spec"].get("replicas", 1)
    st = d.get("status", {})
    return (
        want > 0
        and st.get("observedGeneration", 0) >= d["metadata"].get("generation", 0)
        and st.get("updatedReplicas", 0) == want     # all pods on the NEW spec
        and st.get("replicas", 0) == want            # no old pods left over
        and st.get("availableReplicas", 0) == want   # and they're serving
    )


def read_all() -> dict[str, LiveSilo]:
    """ONE kubectl call for all silos (cheap on the API server, consistent snapshot)."""
    raw = json.loads(kubectl(
        "get", "deployments", "--all-namespaces",
        "-l", "app in (silo-app,postgres)", "-o", "json",
    ))
    live: dict[str, LiveSilo] = {}
    for d in raw["items"]:
        ns = d["metadata"]["namespace"]
        s = live.setdefault(ns, LiveSilo(None, False, False))
        ready = rollout_complete(d)
        if d["metadata"]["labels"]["app"] == "silo-app":
            image = d["spec"]["template"]["spec"]["containers"][0]["image"]
            s.app_version = image.rsplit(":", 1)[-1]
            s.app_ready = ready
        else:
            s.db_ready = ready
    return live
