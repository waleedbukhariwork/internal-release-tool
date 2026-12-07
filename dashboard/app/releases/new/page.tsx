import Link from "next/link";

import { Act } from "@/components/Act";
import { ApiDown } from "@/components/blocks";
import { Flag } from "@/components/Status";
import { getPlan } from "@/lib/api";
import { getMe } from "@/lib/session";

export const metadata = { title: "Plan a release" };

const VERSION = /^v\d{1,4}(\.\d{1,4}){0,2}$/;

/** Plan first, act second: the preflight result is shown BEFORE the button exists. */
export default async function NewReleasePage({ searchParams }: { searchParams: Promise<{ version?: string }> }) {
  const { version = "" } = await searchParams;
  if (!VERSION.test(version)) {
    return (
      <section className="banner tone-warn" role="alert">
        <h2>
          <Flag tone="warn" />
          Enter a version like v5, v5.1 or v5.1.2
        </h2>
        <Link href="/">← Back to overview</Link>
      </section>
    );
  }
  const [res, me] = await Promise.all([getPlan(version), getMe()]);
  if (!res.ok) return <ApiDown message={res.message} status={res.status} />;
  const p = res.data;
  const canary = p.waves[0]?.silos.map((s) => s.silo).join(", ") ?? "the first wave";
  const toDeploy = p.waves.flatMap((w) => w.silos).filter((s) => !s.action.startsWith("skip"));

  return (
    <>
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link href="/">Overview</Link> <span aria-hidden="true">/</span> <span>Plan {version}</span>
      </nav>
      <header className="page-head">
        <p className="kicker">DRY RUN · NOTHING CHANGES YET</p>
        <h1>
          Plan release <span className="h1-accent">{version}</span>
        </h1>
        <p className={`verdict ${p.can_start ? "t-ok" : "t-bad"}`}>
          <Flag tone={p.can_start ? "ok" : "bad"} />
          {p.can_start ? "Preflight passed" : "Preflight failed: nothing will be changed"}
        </p>
      </header>

      {(p.blocker || p.preflight_problems.length > 0) && (
        <section className="banner tone-bad" aria-labelledby="pf-h">
          <h2 id="pf-h">Fix these before starting</h2>
          <ul>
            {p.blocker && <li>{p.blocker}</li>}
            {p.preflight_problems.map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ul>
        </section>
      )}

      <section className="panel" aria-labelledby="waves-h">
        <div className="panel-head">
          <h2 id="waves-h">What will happen</h2>
          <span className="count">{toDeploy.length} to deploy</span>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">WAVE</th>
                <th scope="col">SILO</th>
                <th scope="col">FROM</th>
                <th scope="col">TO</th>
                <th scope="col">STEP</th>
              </tr>
            </thead>
            <tbody>
              {p.waves.flatMap((w, i) =>
                w.silos.map((s) => (
                  <tr key={s.silo}>
                    <td className="num">{w.wave}{i === 0 ? " · canary" : ""}</td>
                    <th scope="row">{s.silo}</th>
                    <td><code>{s.from ?? "–"}</code></td>
                    <td><code>{s.to}</code></td>
                    <td className={s.action.startsWith("skip") ? "step-skip" : "step-go"}>{s.action}</td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </div>
        <ul className="gates-list" aria-label="Gates">
          {p.gates.map((g) => (
            <li key={g}>{g}</li>
          ))}
        </ul>
      </section>

      {p.can_start && (
        <div className="actions-row">
          <Act me={me} perm="rollout" returnTo={`/releases/new?version=${version}`} action="rollout"
            label={`Start canary (${canary})`} command={`shipctl rollout ${version}`} fields={{ version }}
            title={`Start release ${version}?`}
            impact={[
              `Deploys ${version} to the canary first: ${canary}.`,
              "Runs database migrations, then smoke tests. A failure halts the release.",
              `Then waits for an approver before the other ${Math.max(0, toDeploy.length - 1)} silo(s).`,
            ]} />
        </div>
      )}
    </>
  );
}
