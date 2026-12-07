"""The steps of deploying one version to one silo. Each step is idempotent."""
import json
import re
import time
from dataclasses import dataclass, field

from .inventory import ROOT, get_silo
from .kube import KubeError, kubectl

APP_MANIFEST = ROOT / "k8s" / "app" / "app.yaml"
MIGRATIONS = ROOT / "migrations"
SMOKE_SCRIPT = ROOT / "smoke_tests" / "smoke.py"


# ── Migrations ──────────────────────────────────────────────────────────────
def _psql(silo: str, sql: str, tuples: bool = False) -> str:
    args = ["exec", "-i", "-n", silo, "deploy/postgres", "--",
            "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "app", "-d", "app"]
    if tuples:
        args += ["-tA"]
    return kubectl(*args, input=sql, timeout=90)


def run_migrations(silo: str) -> list[str]:
    """Apply any migration not yet recorded in schema_migrations. Returns those applied."""
    _psql(silo, "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now());")
    done = set(_psql(silo, "SELECT name FROM schema_migrations;", tuples=True).split())
    applied = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        if f.name in done:
            continue
        # One transaction: the migration and its record succeed or fail together.
        _psql(silo, f"BEGIN;\n{f.read_text()}\n"
                    f"INSERT INTO schema_migrations(name) VALUES ('{f.name}');\nCOMMIT;")
        applied.append(f.name)
    return applied


# ── App deploy ──────────────────────────────────────────────────────────────
_SAFE = {"version": r"v\d{1,4}(\.\d{1,4}){0,2}", "silo": r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?",
         "region": r"[a-z]{2,8}"}


def _check_manifest_values(**values: str) -> None:
    """Values are substituted into YAML text: anything outside a strict pattern is refused."""
    for key, value in values.items():
        if not re.fullmatch(_SAFE[key], value or ""):
            raise ValueError(f"unsafe {key} {value!r} for manifest substitution")


def deploy_app(silo: str, version: str, timeout: int = 120, region: str | None = None) -> None:
    # `region` is passed only by tenant provisioning (the silo isn't in the inventory yet).
    region = region or get_silo(silo).region
    _check_manifest_values(version=version, silo=silo, region=region)
    manifest = (APP_MANIFEST.read_text()
                .replace("__VERSION__", version).replace("__TENANT__", silo)
                .replace("__REGION__", region))
    kubectl("apply", "-n", silo, "-f", "-", input=manifest)
    kubectl("rollout", "status", "-n", silo, "deploy/app", f"--timeout={timeout}s",
            timeout=timeout + 30)


# ── Artifact check (preflight) ──────────────────────────────────────────────
def artifact_exists(version: str) -> bool:
    """Is the versioned artifact published? Local stand-in: the Docker image store
    (scripts/build.sh builds there). Production: query Artifact Registry for the tag
    and verify its signature/provenance."""
    import subprocess
    try:
        r = subprocess.run(["docker", "image", "inspect", f"silo-app:{version}"],
                           capture_output=True, timeout=20)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# ── Smoke tests (the gate) ──────────────────────────────────────────────────
@dataclass
class SmokeResult:
    passed: bool
    checks: list[dict] = field(default_factory=list)
    error: str = ""

    def summary(self) -> str:
        if self.error:
            return self.error
        failed = [c["check"] for c in self.checks if not c["pass"]]
        return "all checks passed" if not failed else "failed: " + ", ".join(failed)


def run_smoke(silo: str, version: str, timeout: int = 90) -> SmokeResult:
    """Run smoke_tests/smoke.py as a one-off Job inside the silo."""
    # Ship the test script into the silo as a ConfigMap (idempotent apply).
    cm = kubectl("create", "configmap", "smoke-tests", "-n", silo,
                 f"--from-file=smoke.py={SMOKE_SCRIPT}", "--dry-run=client", "-o", "yaml")
    kubectl("apply", "-n", silo, "-f", "-", input=cm)

    job = f"smoke-{version.replace('.', '-')}-{int(time.time())}"
    kubectl("apply", "-n", silo, "-f", "-", input=json.dumps({
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job, "labels": {"app": "smoke-test"}},
        "spec": {
            "backoffLimit": 0,                 # a gate must not silently retry
            "ttlSecondsAfterFinished": 900,    # clean itself up later
            "template": {"spec": {
                "restartPolicy": "Never",
                "containers": [{
                    "name": "smoke",
                    "image": f"silo-app:{version}",   # any image with python works
                    "imagePullPolicy": "Never",
                    "command": ["python", "/tests/smoke.py"],
                    "env": [{"name": "EXPECT_VERSION", "value": version},
                            {"name": "EXPECT_TENANT", "value": silo}],
                    "resources": {"requests": {"cpu": "50m", "memory": "32Mi"},
                                  "limits": {"memory": "96Mi"}},
                    "volumeMounts": [{"name": "tests", "mountPath": "/tests"}],
                }],
                "volumes": [{"name": "tests", "configMap": {"name": "smoke-tests"}}],
            }},
        },
    }))

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = json.loads(kubectl("get", "job", job, "-n", silo, "-o", "json")).get("status", {})
        if st.get("succeeded") or st.get("failed"):
            break
        time.sleep(2)
    else:
        return SmokeResult(False, error=f"smoke job {job} timed out after {timeout}s")

    try:
        logs = kubectl("logs", "-n", silo, f"job/{job}")
    except KubeError as e:
        return SmokeResult(False, error=f"could not read smoke logs: {e}")
    checks = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
    passed = bool(st.get("succeeded")) and bool(checks) and all(c["pass"] for c in checks)
    return SmokeResult(passed, checks)


# ── Migration safety lint (runs in preflight) ───────────────────────────────

# Statements that break the PREVIOUS app version, making rollback unsafe.
DESTRUCTIVE = re.compile(
    r"\b(DROP\s+(COLUMN|TABLE)|RENAME\s+(COLUMN|TO)|"
    r"ALTER\s+COLUMN\s+\w+\s+(TYPE|SET\s+NOT\s+NULL))\b", re.IGNORECASE)
# A destructive migration must declare the minimum version every silo must run first:
#   -- contract: requires-all-silos >= v5
CONTRACT_GUARD = re.compile(r"--\s*contract:\s*requires-all-silos\s*>=\s*(\S+)", re.IGNORECASE)


def version_key(v: str) -> tuple:
    """'v3.1' -> (3, 1), so versions compare correctly ('v10' > 'v9')."""
    return tuple(int(x) for x in v.lstrip("v").split("."))


def lint_migrations(silo_versions: dict[str, str | None]) -> list[str]:
    """Return problems that make the pending migrations unsafe to run."""
    problems = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        sql = f.read_text()
        code = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))
        bad = DESTRUCTIVE.search(code)
        if not bad:
            continue
        guard = CONTRACT_GUARD.search(sql)
        if not guard:
            problems.append(f"{f.name}: destructive '{bad.group(0)}' breaks rollback. "
                            "Use expand/contract, or add '-- contract: requires-all-silos >= vX'")
            continue
        need = guard.group(1)
        behind = [f"{s}={v}" for s, v in silo_versions.items()
                  if not v or version_key(v) < version_key(need)]
        if behind:
            problems.append(f"{f.name}: contract step needs ALL silos >= {need}; "
                            f"still behind: {', '.join(behind)}")
    return problems
