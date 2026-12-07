import Link from "next/link";
import { notFound } from "next/navigation";

import { Act } from "@/components/Act";
import { ApiDown, AuditList, ClusterAlert } from "@/components/blocks";
import { AutoRefresh } from "@/components/client";
import { CheckMark, StatusBadge, fmtTime, toneOf } from "@/components/Status";
import { getSilo } from "@/lib/api";
import { getMe } from "@/lib/session";

export async function generateMetadata({ params }: { params: Promise<{ name: string }> }) {
  return { title: `Silo ${(await params).name}` };
}

export default async function SiloPage({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  if (!/^[a-z0-9-]{1,40}$/.test(name)) notFound();
  const [res, me] = await Promise.all([getSilo(name), getMe()]);
  if (!res.ok) {
    if (res.status === 404) notFound();
    return <ApiDown message={res.message} status={res.status} />;
  }
  const { silo: s, previous_version, cluster, events, smoke, log_error_lines } = res.data;
  const failedChecks = smoke.filter((c) => !c.passed).slice(0, 10);

  return (
    <>
      <AutoRefresh seconds={10} />
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link href="/">Overview</Link> <span aria-hidden="true">/</span> <span>{s.silo}</span>
      </nav>

      <header className={`placard tone-${toneOf(s.state)}`}>
        <div className="stack">
          <p className="kicker">CUSTOMER SILO</p>
          <h1>{s.silo}</h1>
          <p className="meta">
            <span>{s.tenant}</span>
            <span>region {s.region}</span>
            <span>wave {s.wave}{s.wave === 1 ? " (canary)" : ""}</span>
          </p>
        </div>
        <div className="placard-tag">
          <StatusBadge state={s.state} />
          <span>NAMESPACE {s.silo}</span>
        </div>
      </header>

      <ClusterAlert cluster={cluster} />

      <dl className="facts">
        <div>
          <dt>LIVE VERSION</dt>
          <dd><code>{s.live_version ?? "unknown"}</code></dd>
        </div>
        <div>
          <dt>RECORDED VERSION</dt>
          <dd><code>{s.recorded_version ?? "–"}</code></dd>
        </div>
        <div>
          <dt>ROLLBACK TARGET</dt>
          <dd><code>{previous_version ?? "none recorded"}</code></dd>
        </div>
        <div>
          <dt>LIVE HEALTH</dt>
          <dd><StatusBadge state={s.observed_health} /></dd>
        </div>
        <div>
          <dt>DRIFT</dt>
          <dd className={s.drift ? "t-warn" : "muted"}>{s.drift ? "yes: changed outside shipctl" : "none"}</dd>
        </div>
        <div>
          <dt>LAST CHANGE</dt>
          <dd className="mono">{fmtTime(s.updated_at)}</dd>
        </div>
      </dl>

      {s.state === "FAILED" && (
        <section className="banner tone-bad" aria-labelledby="fix-h">
          <h2 id="fix-h">This silo failed its gate</h2>
          <p>Roll back to the recorded version, or re-run the gate if the failure was flaky.</p>
          <div className="actions-row">
            <Act me={me} perm="rollback" returnTo={`/silos/${s.silo}`} action="rollback" tone="danger"
              label="Roll back failed silos" command="shipctl rollback"
              title="Roll back the failed silos of the halted release?"
              impact={[`Re-deploys ${s.silo}'s recorded previous version (${previous_version ?? "unknown"}).`,
                       "Re-runs the smoke tests to prove the rollback worked."]} />
            <Act me={me} perm="verify" returnTo={`/silos/${s.silo}`} action="verify" tone="neutral"
              label={`Re-verify ${s.silo}`} command={`shipctl verify ${s.silo}`} fields={{ silo: s.silo }}
              title={`Re-run the smoke tests on ${s.silo}?`}
              impact={["Use this only if the failure looked flaky (e.g. a timeout)."]} />
          </div>
        </section>
      )}

      <div className="split">
        <section className="panel" aria-labelledby="fail-h">
          <div className="panel-head">
            <h2 id="fail-h">Recent failed checks</h2>
            <span className="count">{failedChecks.length}</span>
          </div>
          {failedChecks.length === 0 ? (
            <p className="empty">No failed smoke checks recorded.</p>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">WHEN</th>
                    <th scope="col">VERSION</th>
                    <th scope="col">CHECK</th>
                    <th scope="col">RESULT</th>
                    <th scope="col">DETAIL</th>
                  </tr>
                </thead>
                <tbody>
                  {failedChecks.map((c) => (
                    <tr key={c.id}>
                      <td className="num mono">{fmtTime(c.ts)}</td>
                      <td><code>{c.version}</code></td>
                      <th scope="row" className="mono">{c.check_name}</th>
                      <td><CheckMark passed={false} /></td>
                      <td className="detail">{c.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel" aria-labelledby="logs-h">
          <div className="panel-head">
            <h2 id="logs-h">Error lines in app logs</h2>
            <span className="meta">last 300 lines</span>
          </div>
          {log_error_lines.length === 0 ? (
            <p className="empty">{cluster.ok ? "No error lines in the last 300 log lines." : "Logs unavailable: cluster unreachable."}</p>
          ) : (
            <div className="terminal">
              <div className="terminal-bar">
                <code>kubectl logs -n {s.silo} deploy/app</code>
                <span>{log_error_lines.length} lines</span>
              </div>
              <pre className="log" tabIndex={0}>{log_error_lines.join("\n")}</pre>
            </div>
          )}
        </section>
      </div>

      <section className="panel" aria-labelledby="hist-h">
        <div className="panel-head">
          <h2 id="hist-h">History</h2>
          <span className="count">{events.length} events</span>
        </div>
        <AuditList entries={events} showSilo={false} />
      </section>
    </>
  );
}
