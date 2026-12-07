import Link from "next/link";
import { notFound } from "next/navigation";

import { ActionBanner, ApiDown, AuditList } from "@/components/blocks";
import { AutoRefresh } from "@/components/client";
import { CheckMark, Flag, StatusBadge, fmtTime } from "@/components/Status";
import { getRelease, type SmokeResult } from "@/lib/api";
import { getMe } from "@/lib/session";

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  return { title: `Release #${(await params).id}` };
}

/** Group smoke rows into runs (one run = one silo, version, context, timestamp). */
function runs(rows: SmokeResult[]) {
  const map = new Map<string, SmokeResult[]>();
  for (const r of rows) {
    const key = `${r.ts}|${r.version}|${r.context}`;
    map.set(key, [...(map.get(key) ?? []), r]);
  }
  return [...map.values()];
}

function SmokeTable({ run }: { run: SmokeResult[] }) {
  const passed = run.filter((c) => c.passed).length;
  return (
    <div className="table-wrap">
      <table className="table">
        <caption>
          Smoke tests · {run[0].context} on <code>{run[0].version}</code> · {fmtTime(run[0].ts)} ·{" "}
          <strong className={passed === run.length ? "t-ok" : "t-bad"}>
            {passed}/{run.length} passed
          </strong>
        </caption>
        <thead>
          <tr>
            <th scope="col">CHECK</th>
            <th scope="col">RESULT</th>
            <th scope="col">TIME</th>
            <th scope="col">ATTEMPTS</th>
            <th scope="col">DETAIL</th>
          </tr>
        </thead>
        <tbody>
          {run.map((c) => (
            <tr key={c.id}>
              <th scope="row" className="mono">{c.check_name}</th>
              <td><CheckMark passed={!!c.passed} /></td>
              <td className="num mono">{c.ms ?? "–"} ms</td>
              <td className="num mono">{c.attempts ?? "–"}</td>
              <td className="detail">{c.passed ? "" : c.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default async function ReleasePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  const [res, me] = await Promise.all([getRelease(Number(id)), getMe()]);
  if (!res.ok) {
    if (res.status === 404) notFound();
    return <ApiDown message={res.message} status={res.status} />;
  }
  const { release: r, action_needed, timeline, waves } = res.data;
  const live = ["RUNNING", "AWAITING_APPROVAL", "PAUSED", "HALTED"].includes(r.status);

  return (
    <>
      {live && <AutoRefresh />}
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link href="/">Overview</Link> <span aria-hidden="true">/</span> <span>Release #{r.id}</span>
      </nav>
      <header className="page-head">
        <p className="kicker">RELEASE</p>
        <h1>
          Release #{r.id} <span className="h1-accent">{r.version}</span> <StatusBadge state={r.status} />
        </h1>
        <p className="meta">
          <span>Started by <strong>{r.actor}</strong></span>
          <span>{fmtTime(r.started_at)}</span>
          <span>last change {fmtTime(r.updated_at)}</span>
          {r.note && <span>{r.note}</span>}
        </p>
      </header>

      {action_needed && (
        <ActionBanner action={action_needed} me={me} returnTo={`/releases/${r.id}`} linkToRelease={false} />
      )}

      <ol className="voyage" aria-label="Rollout waves">
        {waves.map((w, i) => (
          <li key={w.wave} className={`leg${i === 0 ? " leg-canary" : ""}`}>
            <span className="leg-no" aria-hidden="true">{w.wave}</span>
            <div className="leg-body">
              <h2>
                Wave {w.wave} {i === 0 && <span className="chip chip-signal">canary</span>}
              </h2>
              {i === 1 && (
                <p className="leg-gate">
                  <Flag tone="warn" />
                  Human approval gate: one approval promotes all remaining waves
                </p>
              )}
              {w.silos.map((s) => (
                <article key={s.silo} className={`berth${s.touched ? "" : " untouched"}`}>
                  <h3>
                    <Link href={`/silos/${s.silo}`}>{s.silo}</Link> <span className="muted">{s.tenant}</span>
                  </h3>
                  {!s.touched ? (
                    <p className="muted">Not touched by this release.</p>
                  ) : (
                    <>
                      <AuditList entries={s.events} showSilo={false} />
                      {runs(s.smoke).map((run) => (
                        <SmokeTable key={run[0].id} run={run} />
                      ))}
                      {s.smoke.length === 0 && (
                        <p className="muted">No per-check smoke results stored for this release.</p>
                      )}
                    </>
                  )}
                </article>
              ))}
            </div>
          </li>
        ))}
      </ol>

      <section className="panel" aria-labelledby="tl-h">
        <div className="panel-head">
          <h2 id="tl-h">Release timeline</h2>
          <span className="count">{timeline.length} events</span>
        </div>
        <AuditList entries={timeline} showSilo={false} />
      </section>
    </>
  );
}
