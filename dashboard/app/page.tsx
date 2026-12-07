import Link from "next/link";

import { ActionBanner, ApiDown, AuditList, ClusterAlert } from "@/components/blocks";
import { AutoRefresh, Freshness } from "@/components/client";
import { Flag, StatusBadge, fmtShort, toneOf, type Tone } from "@/components/Status";
import type { SiloRow } from "@/lib/api";
import { getOverview } from "@/lib/api";
import { getMe } from "@/lib/session";

const NEEDS_ATTENTION = ["FAILED", "DEGRADED", "MISSING"];

/** The card's colour: its release state, unless live health says something worse. */
function siloTone(s: SiloRow): Tone {
  const t = toneOf(s.state);
  return t === "ok" && s.observed_health !== "HEALTHY" ? toneOf(s.observed_health) : t;
}

function SiloContainer({ s }: { s: SiloRow }) {
  const version = s.live_version ?? s.recorded_version;
  return (
    <article className={`container tone-${siloTone(s)}`} aria-labelledby={`silo-${s.silo}`}>
      <div className="container-head">
        <div>
          <Link id={`silo-${s.silo}`} className="container-name" href={`/silos/${s.silo}`}>
            {s.silo}
          </Link>
          <div className="container-tenant">{s.tenant}</div>
        </div>
        <span className="region" title={`Region: ${s.region}`}>
          {s.region.toUpperCase()}
        </span>
      </div>
      <div className="container-version">
        <small>VERSION</small>
        {version ?? "–"}
      </div>
      <div className="container-states">
        <StatusBadge state={s.state} />
        {s.observed_health !== s.state && (
          <span className="muted mono" aria-label={`Live health: ${s.observed_health}`}>
            live <StatusBadge state={s.observed_health} />
          </span>
        )}
      </div>
      {s.drift && (
        <p className="container-drift" title="Someone changed this silo outside shipctl">
          Drift: recorded {s.recorded_version}, live {s.live_version}
        </p>
      )}
    </article>
  );
}

export default async function OverviewPage() {
  const [res, me] = await Promise.all([getOverview(), getMe()]);
  if (!res.ok) {
    return (
      <>
        <AutoRefresh />
        <ApiDown message={res.message} status={res.status} />
      </>
    );
  }
  const o = res.data;
  const failing = o.silos.filter((s) => NEEDS_ATTENTION.includes(s.state) ||
    ["DEGRADED", "MISSING"].includes(s.observed_health));
  const drifted = o.silos.filter((s) => s.drift);
  const versions = [...new Set(o.silos.map((s) => s.live_version ?? s.recorded_version ?? "–"))];
  const waves = [...new Set(o.silos.map((s) => s.wave))].sort((a, b) => a - b);
  const latest = o.releases[0];

  return (
    <>
      <AutoRefresh />
      <header className="page-head">
        <p className="kicker">FLEET OVERVIEW</p>
        <h1>
          {versions.length === 1 ? (
            <>
              All {o.silos.length} silos on <span className="h1-accent">{versions[0]}</span>
            </>
          ) : (
            <>Fleet split across {versions.length} versions</>
          )}
        </h1>
        <p className="meta">
          <span className={o.cluster.ok ? "t-ok" : "t-bad"}>
            cluster {o.cluster.ok ? "reachable" : "unreachable"}
          </span>
          <Freshness iso={o.generated_at} />
        </p>
      </header>

      <dl className="stats" aria-label="Fleet summary">
        <div className="stat">
          <dt>SILOS</dt>
          <dd>{o.silos.length}</dd>
          <dd className="stat-sub">in {waves.length} rollout {waves.length === 1 ? "wave" : "waves"}</dd>
        </div>
        <div className={`stat ${o.silos.length - failing.length === o.silos.length ? "is-ok" : ""}`}>
          <dt>HEALTHY</dt>
          <dd>{o.silos.length - failing.length}</dd>
          <dd className="stat-sub">pass health checks</dd>
        </div>
        <div className={`stat ${failing.length ? "is-bad" : ""}`}>
          <dt>NEED ATTENTION</dt>
          <dd>{failing.length}</dd>
          <dd className="stat-sub">{failing.length ? failing.map((s) => s.silo).join(", ") : "none"}</dd>
        </div>
        <div className={`stat ${drifted.length ? "is-warn" : ""}`}>
          <dt>DRIFT</dt>
          <dd>{drifted.length}</dd>
          <dd className="stat-sub">changed outside shipctl</dd>
        </div>
        <div className="stat">
          <dt>LATEST RELEASE</dt>
          <dd>{latest ? `#${latest.id}` : "–"}</dd>
          <dd className="stat-sub">{latest ? `${latest.version} · ${latest.status.replace(/_/g, " ").toLowerCase()}` : "none yet"}</dd>
        </div>
      </dl>

      <ClusterAlert cluster={o.cluster} />
      {o.action_needed && <ActionBanner action={o.action_needed} me={me} returnTo="/" />}

      <section className="panel lanes-wrap" aria-labelledby="silos-h">
        <div className="panel-head">
          <h2 id="silos-h">Silos by rollout wave</h2>
          <p className="meta">Releases move left to right. One approval after the canary.</p>
        </div>
        <div className="lanes">
          {waves.map((w, i) => {
            const silos = o.silos.filter((s) => s.wave === w);
            return [
              i === 1 && (
                <div key="gate" className="gate" role="note" aria-label="Approval gate: a second person approves before later waves">
                  <Flag tone="warn" />
                  <span>APPROVAL GATE</span>
                </div>
              ),
              <section key={w} className={`lane${i === 0 ? " lane-canary" : ""}`} aria-label={`Wave ${w}`}>
                <div className="lane-head">
                  <h3>Wave {w}</h3>
                  {i === 0 ? <span className="chip chip-signal">canary</span> : <span className="count">{silos.length}</span>}
                </div>
                {silos.map((s) => (
                  <SiloContainer key={s.silo} s={s} />
                ))}
              </section>,
            ];
          })}
        </div>
        {o.unmanaged_namespaces.length > 0 && (
          <p className="container-drift">
            Running in the cluster but not in the inventory: {o.unmanaged_namespaces.join(", ")}
          </p>
        )}
      </section>

      <div className="split">
        <section className="panel" aria-labelledby="rel-h">
          <div className="panel-head">
            <h2 id="rel-h">Releases</h2>
            {!o.action_needed && (
              <form action="/releases/new" method="get" className="new-release">
                <div className="field">
                  <label htmlFor="version">Plan a release</label>
                  <input id="version" name="version" className="input input-mono" placeholder="v5.1" required
                    pattern="v[0-9]{1,4}(\.[0-9]{1,4}){0,2}" title="e.g. v5, v5.1 or v5.1.2"
                    autoComplete="off" spellCheck={false} />
                </div>
                <button type="submit" className="btn btn-primary btn-small btn-arrow">Plan</button>
              </form>
            )}
          </div>
          {o.releases.length === 0 ? (
            <p className="empty">No releases yet. Start one with <code>shipctl rollout vX</code>.</p>
          ) : (
            <ol className="releases">
              {o.releases.map((r) => (
                <li key={r.id}>
                  <Link className="rel-id" href={`/releases/${r.id}`} aria-label={`Release ${r.id}, ${r.version}`}>
                    #{r.id}
                  </Link>
                  <span className="rel-version">{r.version}</span>
                  <StatusBadge state={r.status} />
                  <span className="rel-meta">
                    {r.actor} · {fmtShort(r.started_at)}
                    {r.note ? ` · ${r.note}` : ""}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </section>

        <section className="panel" aria-labelledby="audit-h">
          <div className="panel-head">
            <h2 id="audit-h">Audit log</h2>
            <span className="meta">latest {Math.min(8, o.audit.length)} · append-only</span>
          </div>
          <AuditList entries={o.audit.slice(0, 8)} />
        </section>
      </div>
    </>
  );
}
