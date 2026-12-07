import Link from "next/link";

import type { Action, AuditEntry, Cluster } from "@/lib/api";
import type { Me } from "@/lib/session";

import { Act } from "./Act";
import { CopyCommand } from "./client";
import { Flag, fmtShort, fmtTime, type Tone } from "./Status";

/** Only rendered when a human must act. The most important thing on the page. */
export function ActionBanner({
  action, me, returnTo, linkToRelease = true,
}: { action: Action; me: Me | null; returnTo: string; linkToRelease?: boolean }) {
  // Halted with nothing failing any more = waiting on a human, not an emergency.
  const readyToResume = action.kind === "halted" && action.failed_silos?.length === 0;
  const tone: Tone = readyToResume ? "warn"
    : ({ approval: "warn", halted: "bad", paused: "idle", running: "busy", busy: "busy" } as const)[action.kind];
  const v = action.version;
  return (
    <section className={`banner tone-${tone}`} aria-labelledby="action-title">
      <div className="banner-head">
        <h2 id="action-title">
          <Flag tone={tone} live />
          {action.title}
        </h2>
        {linkToRelease && (
          <Link href={`/releases/${action.release_id}`}>View release #{action.release_id} →</Link>
        )}
      </div>
      <p>{action.detail}</p>
      <div className="actions-row">
        {action.kind === "approval" && (
          <Act me={me} perm="approve" returnTo={returnTo} action="approve" tone="primary"
            label="Approve" command={`shipctl rollout ${v} --approve`}
            title={`Approve release #${action.release_id} (${v})?`}
            impact={["Promotes the release to every remaining wave.",
                     "Each silo still has to pass its smoke-test gate; a failure halts the rollout."]}
            blockedReason={me && me.username === action.started_by
              ? `You started this release, so someone else must approve it (separation of duties).`
              : null} />
        )}
        {action.kind === "halted" && action.failed_silos?.length === 0 && (
          <Act me={me} perm="rollout" returnTo={returnTo} action="rollout" label="Resume release"
            command={`shipctl rollout ${v}`} fields={{ version: v }}
            title={`Resume release #${action.release_id} (${v})?`}
            impact={["Continues with the silos not yet on this version, wave by wave.",
                     "Each silo still passes its smoke-test gate; approval is still required after the canary."]} />
        )}
        {action.kind === "halted" && !!action.failed_silos?.length && (
          <>
            <Act me={me} perm="rollback" returnTo={returnTo} action="rollback" tone="danger"
              label="Roll back failed silos" command="shipctl rollback"
              title={`Roll back ${action.failed_silos?.join(", ") || "the failed silos"}?`}
              impact={["Re-deploys each failed silo's recorded previous version.",
                       "Re-runs the smoke tests to prove the rollback worked.",
                       "Database migrations are not reversed (they are backward compatible)."]} />
            {action.failed_silos?.map((silo) => (
              <Act key={silo} me={me} perm="verify" returnTo={returnTo} action="verify" tone="neutral"
                label={`Re-verify ${silo}`} command={`shipctl verify ${silo}`} fields={{ silo }}
                title={`Re-run the smoke tests on ${silo}?`}
                impact={["Use this only if the failure looked flaky (e.g. a timeout).",
                         "If the checks pass, the silo is marked healthy and the release can resume."]} />
            ))}
          </>
        )}
        {action.kind === "paused" && (
          <Act me={me} perm="rollout" returnTo={returnTo} action="rollout" label="Resume"
            command={`shipctl rollout ${v}`} fields={{ version: v }}
            title={`Resume release #${action.release_id} (${v})?`}
            impact={["Continues with the next silo that isn't done yet.", "Finished silos are skipped."]} />
        )}
        {action.kind === "running" && (
          <Act me={me} perm="pause" returnTo={returnTo} action="pause" tone="neutral" label="Pause"
            command="shipctl pause" title={`Pause release #${action.release_id}?`}
            impact={["Stops before the next silo. The silo in progress finishes its step.",
                     "Resume any time; nothing is rolled back."]} />
        )}
      </div>
    </section>
  );
}

export function ClusterAlert({ cluster }: { cluster: Cluster }) {
  if (cluster.ok) return null;
  return (
    <section className="banner tone-bad" role="alert">
      <h2>
        <Flag tone="bad" />
        Cluster unreachable: live state unknown
      </h2>
      <p>
        Showing the last state shipctl recorded. Live versions and health show as
        <strong> Unknown</strong> until the cluster answers.
      </p>
      <div className="terminal">
        <pre className="log">{cluster.error}</pre>
      </div>
    </section>
  );
}

export function ApiDown({ message, status }: { message: string; status: number | null }) {
  const unreachable = status === null;
  return (
    <section className="banner tone-bad" role="alert">
      <h2>
        <Flag tone="bad" />
        {unreachable ? "Can't reach the shipctl API" : `The shipctl API returned an error (${status})`}
      </h2>
      <p>{message}</p>
      {unreachable ? (
        <>
          <p className="hint">Start the API from the repository root:</p>
          <CopyCommand command=".venv/bin/python -m shipctl.api" />
        </>
      ) : (
        <p className="hint">Check the API process output for the error. Nothing was changed on any silo.</p>
      )}
    </section>
  );
}

function logClass(action: string): string | undefined {
  if (/fail|halt|denied|locked/.test(action)) return "log-bad";
  if (/await|approve|pause/.test(action)) return "log-gate";
  if (/pass|done|ready/.test(action)) return "log-good";
  return undefined;
}

export function AuditList({ entries, showSilo = true }: { entries: AuditEntry[]; showSilo?: boolean }) {
  if (!entries.length) return <p className="empty">No activity recorded yet.</p>;
  return (
    <ol className="logbook">
      {entries.map((a) => (
        <li key={a.id} className={logClass(a.action)}>
          <time className="log-time" dateTime={a.ts} title={fmtTime(a.ts)}>
            {fmtShort(a.ts)}
          </time>
          <span className="log-line">
            <span className="log-action">{a.action}</span>
            {showSilo && a.silo && (
              <Link className="log-silo" href={`/silos/${a.silo}`}>
                {a.silo}
              </Link>
            )}
            <span className="log-actor">by {a.actor}</span>
          </span>
          {a.detail && <span className="log-detail">{a.detail}</span>}
        </li>
      ))}
    </ol>
  );
}
