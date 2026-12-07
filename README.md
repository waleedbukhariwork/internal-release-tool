# shipctl: safe releases across isolated customer silos

`shipctl` is a release-orchestration tool for single-tenant SaaS, where every customer
runs in its own isolated environment (a **silo**). It replaces "upgrade 30 environments
by hand" with a repeatable, gated, auditable, recoverable workflow.

## Status: version 1

| | |
|---|---|
| **Built and tested** | Preflight, canary, approval gate, waves, smoke-test gates, halt, rollback with re-verification, expand/contract migrations, release lock, RBAC with separation of duties, audit log, web dashboard, tenant provisioning (CLI) |
| **Runs on** | A local Kubernetes cluster (Docker Desktop) with three test tenants, standing in for GKE |
| **Tests** | 117 automated tests (`pytest`) and 22 browser checks (`e2e/run.sh`), plus failure rehearsals on the cluster |
| **Next** | GKE, Artifact Registry with signed images, keyless deploys from GitHub Actions, Postgres state store, SSO, moving tenants between environments |

Each local piece maps to a production equivalent on GCP/GKE (see the end of this file).

![Fleet overview: three silos on v5, in rollout waves, with the approval gate after the canary](docs/images/shipctl-overview.png)

*Fleet overview: every silo in its rollout wave, one approval gate after the canary, release history and audit log.*

![Release #3: the canary passed, globex failed its smoke gate, the release halted and globex was rolled back; initech was never touched](docs/images/shipctl-release-3.png)

*Release #3, a real failure rehearsal: the canary passed, globex (EU) failed its gate, the release halted, globex was rolled back, and initech was never touched.*

## What it does

| Capability | How |
|---|---|
| **Target inventory** | `inventory.yaml`: every silo, its tenant, rollout wave and config |
| **Versioned artifacts** | One image per version (`silo-app:v4.1`), the same bytes in every silo |
| **Preflight checks** | Cluster reachable, all silos healthy, no drift, no other release, migrations rollback-safe |
| **Staged rollout** | Wave 1 (canary) → **human approval** → remaining waves |
| **Health / QA gates** | Smoke tests run as a Job *inside* each silo after every deploy |
| **Halt on failure** | A failed gate stops the release. Untouched silos stay untouched. |
| **Rollback** | Re-deploys each silo's *recorded* previous version, then **re-verifies** it |
| **Safe DB changes** | Expand/contract. Destructive SQL is blocked unless guarded by a minimum version on every silo. |
| **Per-silo status + drift** | `shipctl status` compares recorded and live state |
| **RBAC + separation of duties** | `policy.yaml`. A release's starter cannot approve it. |
| **Audit log** | Append-only: who, what, when, which silo, including denied attempts |
| **Idempotent / resumable** | Every step is saved. Re-running skips finished silos. |

## Architecture

```
                 ┌──────────────── shipctl (Python CLI) ───────────────┐
 operator ─────► │ policy  ─► preflight ─► waves ─► per-silo pipeline   │
 approver ─────► │ (RBAC)     (health,      (canary,   migrate → deploy │
                 │             drift, lint)  approval)  → smoke gate    │
                 │                   │                                  │
                 │          state store (SQLite): silo_state,           │
                 │          releases (lock), audit_log                  │
                 └──────────────────┬───────────────────────────────────┘
                                    │ kubectl (scoped credentials)
              ┌─────────────────────┼──────────────────────┐
        ┌─────▼─────┐         ┌─────▼─────┐          ┌─────▼─────┐
        │ ns: acme  │         │ ns: globex│          │ ns:initech│   one namespace
        │ wave 1    │         │ wave 2    │          │ wave 3    │   per customer
        │ app + PG  │         │ app + PG  │          │ app + PG  │   + ResourceQuota
        └───────────┘         └───────────┘          └───────────┘
```

Per-silo pipeline and states:
```
HEALTHY ─► DEPLOYING ─► VERIFYING ─► HEALTHY
               │             │
               └──► FAILED ◄─┘ ─► (rollback) ROLLING_BACK ─► ROLLED_BACK
```

## Quick start

Requirements: Docker Desktop with Kubernetes enabled (kind mode recommended; at least
3.5 GB of memory for Docker), Python 3.11+, Node.js 22, and Google Chrome for the browser tests.

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q                       # unit tests, no cluster needed

./scripts/phase1-setup.sh                 # silos: namespaces + resource quotas
./scripts/phase2-deploy.sh v1             # build v1, then Postgres + migrations + app in every silo
.venv/bin/shipctl status                  # adopts what is running as the baseline
```

`phase1-setup.sh` creates its own kind cluster if the `kind` CLI is installed; otherwise
it uses Docker Desktop's cluster.

## Repository layout

```
shipctl/          CLI, planner, deploy steps, state store, RBAC, auth, API, MCP server
dashboard/        Next.js web console (server-rendered; the browser never calls the API)
app/              the sample product each silo runs (FastAPI + Postgres)
smoke_tests/      the release gate, run as a Kubernetes Job inside each silo
migrations/       SQL migrations; migrations/later/ holds contract steps not yet allowed
k8s/              silo namespaces and quotas, app and Postgres manifests
scripts/          cluster setup, image build/load, start.sh for API + dashboard
tests/            pytest suites      e2e/   browser tests (Chrome DevTools Protocol)
inventory.yaml    which silos exist and their rollout wave
policy.yaml       who may do what (RBAC + separation of duties)
```

## Commands

| Command | Who | What |
|---|---|---|
| `shipctl status [--json]` | anyone | Per-silo board: recorded vs live version, state, drift |
| `shipctl rollout VERSION` | operators | Preflight + canary wave, then stops at the approval gate |
| `shipctl rollout VERSION --approve` | approvers (not the starter) | Promote to remaining waves |
| `shipctl pause` | operators | Stop before the next silo. Resume by re-running `rollout`. |
| `shipctl rollback [--all]` | operators | Revert failed silos (or the whole release) and re-verify |
| `shipctl verify SILO` | operators | Re-run the smoke gate on one silo |
| `shipctl audit [--limit N]` | anyone | Who did what, when |
| `shipctl tenant create NAME --tenant "X" --region uk` | operators (`provision`) | New customer silo: namespace, quota, DB secret, Postgres, migrations, app at the fleet version, smoke gate, **then** inventory. Re-run resumes a failed attempt. |
| `shipctl tenant list` | anyone | Provisioning records: status, last step, who started it |
| `shipctl tenant cleanup NAME` | approvers (`deprovision`), not the starter | Delete a failed attempt. Refuses live silos and namespaces shipctl didn't create. |

Only one release may be open at a time. The database enforces this with a unique index, so
two people starting at the same moment can't both win. Releases and tenant provisioning
also block each other.

`.github/workflows/release.yml` shows the production pipeline (OIDC → Workload Identity
Federation, immutable tags, provenance, canary). It is skipped until GCP is configured.
The header lists what shipctl must change first.

Ship a new version: `./scripts/build.sh v5 && shipctl rollout v5`.

## Dashboard (web console)

```bash
.venv/bin/shipctl user add alice     # create a sign-in (password prompted)
./scripts/start.sh                   # API (127.0.0.1:8787) + dashboard (127.0.0.1:3000)
                                     # builds if needed; Ctrl+C stops both; a crash stops both
./scripts/start.sh --rebuild         # after changing dashboard code
./e2e/run.sh                         # browser E2E (isolated DB, 22 checks)
```
Ports: `SHIPCTL_API_PORT`, `SHIPCTL_WEB_PORT`. OpenAPI docs: http://127.0.0.1:8787/docs

Viewing needs no account. Signing in shows the actions your role allows.

| Screen | Answers / actions |
|---|---|
| **Overview** | Which silos need attention (recorded state vs live health, drift), what a human must do next, recent releases, audit log. **Buttons:** Approve · Roll back · Re-verify · Resume · Pause. **New release** → plan |
| **Plan vX** | Preflight result and wave plan **before** any button exists. **Start canary** only if preflight passed |
| **Job #N** | Live output of the action you started, who ran it, exit code, what to do next |
| **Release #N** | Waves → silos → steps, every smoke check (pass/fail, time, retries), timeline |
| **Silo** | Live vs recorded version, rollback target, failed checks, log errors, history |
| **Profile** | Your roles, every action marked allowed or not, the rules that always apply, your recent activity |

How actions stay safe:
- **Sign-in:** local accounts (scrypt-hashed passwords, 8h sessions stored only as hashes,
  same error for unknown user and wrong password, lockout after 5 failures).
  Production: swap in SSO/OIDC behind the same interface.
- **Authorization on the server,** not the UI: the API checks the RBAC policy (including
  separation of duties) and then runs the **whitelisted CLI command** as a job, passing the
  verified user, so the CLI enforces RBAC, locking and auditing again. The UI only
  *explains* up front (disabled buttons always say why).
- **Server decides what's approved:** "Approve" always targets the release that is actually
  waiting. A client can't make it approve a different version.
- **Confirmation dialogs** say what will change. Cancel has focus by default, and the
  danger action is red.
- **CSRF:** Next.js Origin check on Server Actions + `SameSite=Lax` `HttpOnly` `Secure` cookie.
- **Content-Security-Policy** (`dashboard/proxy.ts`): a fresh nonce per request plus
  `'strict-dynamic'`, no `'unsafe-inline'` for scripts, `frame-ancestors 'none'`,
  `form-action 'self'`, `object-src 'none'`. `upgrade-insecure-requests` is only sent over
  HTTPS, because on `http://127.0.0.1` it would rewrite the app's own asset URLs. The E2E
  verifies zero violations on every page and that an injected `<img onerror>` XSS is refused.
- **One job at a time** (pause is always allowed). Jobs left running by a crashed API are
  marked *Interrupted*. Every step is idempotent, so re-running is safe.

UX and accessibility: problems float to the top; data freshness is shown (stale > 30s is
flagged); cluster unreachable → "Unknown", never a guess; every status = signal flag + word +
colour (never colour alone); all text meets WCAG AA contrast in both themes; semantic tables;
visible focus; skip link; light and dark themes from the OS setting; works down to phone
width; reduced-motion respected; real 404s. Fonts are self-hosted, so the CSP stays
`font-src 'self'`.

## AI agent integration (Claude Code)

Agents are useful for investigation and planning. They must not be able to ship,
approve or destroy anything. Three layers enforce that:

| Layer | What | Enforced by |
|---|---|---|
| **1. Scoped tools** | MCP server `shipctl` (`.mcp.json`) exposes 4 tools, all `read_only_hint`: `get_silo_status`, `get_audit_log`, `plan_rollout`, `explain_failure`. There is **no** deploy, approve or rollback tool. | `shipctl/mcp_server.py`. The DB is opened with SQLite `mode=ro`. |
| **2. Guard hook** | `PreToolUse` hook blocks: deleting silos/volumes/secrets, reading secret values, destructive SQL, `shipctl --approve`, identity spoofing (`SHIPCTL_ACTOR=`), and edits to `policy.yaml`, the audit DB or the hooks themselves. **Fails closed** (`onFailure: block`). | `.claude/settings.json`, `.claude/hooks/guard.py` |
| **3. RBAC** | Even a command that slips past the hook needs the right role, and approval needs a *different* person. | `policy.yaml`, `shipctl/policy.py` |

Typical agent flow: *"Is it safe to ship v5?"* → `plan_rollout("v5")` → the agent reports
blockers (e.g. "artifact not built") or the wave plan → **a human** runs `shipctl rollout v5`.

Shared logic: `plan_rollout` and `shipctl rollout` call the same `shipctl/planner.py`,
so the agent and the human always get the same preflight answer.

**Limits (stated plainly):** the guard matches command *text*. It catches mistakes and
obvious misuse, not a determined adversary (e.g. obfuscated shell, or a script that
edits files). It also gives false positives (it blocks `echo "kubectl delete ns acme"`).
The real boundary is credentials: an agent's identity must not hold permissions to do
damage in the first place.

## Testing

| Layer | What it proves | Run |
|---|---|---|
| **Unit and safety** (`tests/test_safety.py`, `test_tenants.py`) | RBAC and separation of duties, migration lint, health rules ("0 of 0 ready" is not healthy), the release lock under a race, a read-only database connection that cannot write, provisioning resume and cleanup rules, YAML-injection refusal | `pytest -q` |
| **API and auth** (`test_api.py`, `test_auth_actions.py`) | Sign-in, lockout, hashed sessions, permission checks on every action, approve targets the waiting release only, one job at a time | `pytest -q` |
| **Contracts** (`test_mcp_contract.py`, `test_guard.py`, `test_release_workflow.py`) | The agent gets exactly the read-only tools and they reject bad input, the guard blocks what it must and allows safe commands, the release workflow keeps its security rules | `pytest -q` |
| **Browser** (`e2e/`) | 22 checks in headless Chrome against a real API and dashboard with an isolated database: roles, dialogs, separation of duties, cookie flags, CSP with zero violations, a simulated XSS being refused | `./e2e/run.sh` |
| **Failure rehearsals** | Real releases broken on purpose on the cluster: a gate failure at a non-canary silo (release #3), a failure after a migration (release #5), a gate that failed and then passed on re-verify (release #1) | the audit log |

117 automated tests in total; CI runs them on every pull request, plus a dashboard type check and build.

## Runbook

**A smoke gate failed (release HALTED)**
1. `shipctl status`: which silo is `FAILED`? Others are untouched.
2. Read the failed checks in the rollout output, then `kubectl logs -n <silo> deploy/app`.
3. Real bug → `shipctl rollback`, fix, ship a new version (roll forward).
   Flaky check (timeouts) → fix the test, then `shipctl verify <silo>` and re-run `rollout`.

**Rollback itself failed (release stays HALTED, "ESCALATE")**
The previous version did not pass smoke tests. Do not retry blindly. Check the database
and config of that silo, and involve the service owner. Other silos are unaffected.

**Drift reported**
Someone changed a silo outside shipctl. Find out who (`kubectl describe`, cloud audit
logs). Then either redeploy the recorded version or adopt the change deliberately.

**Preflight: migration blocked**
Destructive SQL (DROP, RENAME, TYPE change, SET NOT NULL) breaks rollback. Split it:
- *expand* (additive) now,
- *contract* later, marked `-- contract: requires-all-silos >= vX`. shipctl blocks it
  until every silo runs vX or newer (see `migrations/later/`).

**Process crashed mid-rollout**
Just re-run `shipctl rollout VERSION`. State is saved after every step, and finished
silos are skipped.

## Design decisions

- **Make risk hard, recovery easy.** Promotion needs an approver. Rollback and pause do not.
- **Rollback re-deploys from the record**, not `kubectl rollout undo`, so the state store
  stays the source of truth.
- **A rollback isn't done until it's verified** by the same smoke tests.
- **Retry transient errors only.** Timeouts are retried with backoff. Wrong answers
  (HTTP 500, wrong version) fail immediately, so flakiness can't hide real bugs.
- **Migrations before code, expand-only during releases**, so the previous app version
  always works on the current schema.
- **Health = Kubernetes' rollout-complete rule** (all replicas updated, available, more
  than 0). "0 of 0 ready" is not healthy, which a test caught.

## Local stand-in → production equivalent

| Here | Production (GCP) |
|---|---|
| Docker Desktop Kubernetes (kind mode) | GKE |
| Namespace per silo | Namespace, cluster or GCP project per tenant |
| `scripts/load-image.sh` | Push to Artifact Registry (+ signing/provenance) |
| Kubernetes Secret | Secret Manager + Workload Identity |
| SQLite state store | Postgres (or Temporal for durable workflows) |
| OS user / `SHIPCTL_ACTOR` | SSO / OIDC identity. CI via Workload Identity Federation. |
| `kubectl` with admin context | Scoped service account per environment, short-lived tokens |
| CLI approvals | GitHub Environments required reviewers, or a console |

## Security notes

- **Input validation:** versions are substituted into Kubernetes YAML, so they must match
  `^v\d{1,4}(\.\d{1,4}){0,2}$`. This is checked in the CLI, the API, `deploy_app` and
  `build.sh` (it blocks YAML injection such as `"v1\n  hostNetwork: true"`). Tenant
  provisioning builds Kubernetes objects as JSON from validated values, never by text
  substitution.
- **Preflight checks the artifact exists** before touching any silo.
- **CI has read-only permissions** and no cloud credentials.
- **Not yet protected by the guard:** `.mcp.json` (an agent could register extra
  MCP servers). A human should add it to the guard's protected list. The guard
  correctly refuses to let the agent edit its own guardrails.

## Known limitations (next steps)

- **One canary cannot cover every tenant's config.** The v3 tax bug passed the US canary
  and failed only for the EU tenant. Next: validate per-silo config in preflight.
- **Tenant provisioning is tested against a simulated cluster only**; it has not yet
  created a real silo. Tenant moves and offboarding are not built.
- **The release lock is atomic for starting a release**, but resuming one is not
  leased: two people resuming the same release at once is not prevented. Next: a lease
  with a heartbeat, or a durable workflow engine.
- **State is a local SQLite file**, so `release.yml` cannot run in CI yet (a runner is
  discarded after each job). Next: Postgres.
- **Identity is local** (accounts in the state store, `SHIPCTL_ACTOR` for the CLI).
  Next: SSO/OIDC, and Workload Identity Federation for CI.
- **No NetworkPolicy** between silo namespaces; isolation is namespaces plus quotas.
- Smoke tests write `__smoke__` rows into tenant databases. Next: a dedicated synthetic account.
- Silos within a wave are deployed one at a time. Next: bounded parallelism.
- CI targets Python 3.12; local development used Python 3.15.

## License

Copyright © 2026 Waleed Bukhari. All rights reserved. The source is published for review;
no licence to use, copy or distribute it is granted.
