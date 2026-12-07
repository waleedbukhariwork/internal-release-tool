import { redirect } from "next/navigation";

import { AuditList } from "@/components/blocks";
import { Flag } from "@/components/Status";
import { getOverview } from "@/lib/api";
import { getMe } from "@/lib/session";

export const metadata = { title: "Profile" };

/** What each RBAC permission lets you do, in plain words. Order = most to least common. */
const PERMISSIONS: { perm: string; what: string; where: string }[] = [
  { perm: "rollout", what: "Start a release: preflight, then the canary wave", where: "dashboard + CLI" },
  { perm: "approve", what: "Promote a release past the canary (never one you started)", where: "dashboard + CLI" },
  { perm: "rollback", what: "Return failed silos to their recorded version, then re-test", where: "dashboard + CLI" },
  { perm: "pause", what: "Stop a running release before its next silo", where: "dashboard + CLI" },
  { perm: "verify", what: "Re-run the smoke-test gate on one silo", where: "dashboard + CLI" },
  { perm: "provision", what: "Create a new customer silo", where: "CLI only" },
  { perm: "deprovision", what: "Delete a failed provisioning attempt (never one you started)", where: "CLI only" },
];

export default async function ProfilePage() {
  const me = await getMe();
  if (!me) redirect("/login?next=/me");
  const overview = await getOverview();
  const mine = overview.ok ? overview.data.audit.filter((a) => a.actor === me.username) : [];
  const known = new Set(PERMISSIONS.map((p) => p.perm));
  const rows = [
    ...PERMISSIONS,
    ...me.can.filter((p) => !known.has(p)).map((perm) => ({ perm, what: "Defined in the policy", where: "–" })),
  ];

  return (
    <>
      <header className="crew">
        <div className="crew-badge" aria-hidden="true">
          {me.username.slice(0, 1).toUpperCase()}
        </div>
        <div className="stack">
          <p className="kicker">YOUR ACCOUNT</p>
          <h1>{me.username}</h1>
          <div className="roles" aria-label="Your roles">
            {me.roles.length ? (
              me.roles.map((r) => (
                <span key={r} className="chip chip-signal">
                  {r}
                </span>
              ))
            ) : (
              <span className="chip">no roles: view only</span>
            )}
            <span className="chip">
              {me.can.length} of {rows.length} actions allowed
            </span>
          </div>
        </div>
      </header>

      <div className="split">
        <section className="panel" aria-labelledby="perm-h">
          <div className="panel-head">
            <h2 id="perm-h">What you can do</h2>
            <span className="meta">from the RBAC policy</span>
          </div>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">ACTION</th>
                  <th scope="col">WHAT IT DOES</th>
                  <th scope="col">WHERE</th>
                  <th scope="col">YOU</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => {
                  const ok = me.can.includes(p.perm);
                  return (
                    <tr key={p.perm}>
                      <th scope="row" className="mono">{p.perm}</th>
                      <td>{p.what}</td>
                      <td className="muted num">{p.where}</td>
                      <td>
                        {ok ? (
                          <span className="perm-yes"><Flag tone="ok" />Allowed</span>
                        ) : (
                          <span className="perm-no"><Flag tone="idle" />Not allowed</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="panel" aria-labelledby="rules-h">
          <div className="panel-head">
            <h2 id="rules-h">Rules that always apply</h2>
          </div>
          <ul className="rules">
            <li>
              <Flag tone="warn" />
              <span>
                <strong>Four eyes on promotion.</strong> You can&apos;t approve a release you started,
                or clean up a tenant you started provisioning. A second person signs off.
              </span>
            </li>
            <li>
              <Flag tone="busy" />
              <span>
                <strong>Recovery is never gated.</strong> Every operator can pause and roll back, so
                an incident never waits in an approval queue.
              </span>
            </li>
            <li>
              <Flag tone="ok" />
              <span>
                <strong>Everything is recorded.</strong> Each action, including denied attempts, is
                written to the append-only audit log under your name.
              </span>
            </li>
            <li>
              <Flag tone="idle" />
              <span>
                <strong>Roles live in the policy, not here.</strong> Your sign-in proves who you are;
                <code>policy.yaml</code> decides what you may do. Changing it is a reviewed, human change.
              </span>
            </li>
          </ul>
        </section>
      </div>

      <section className="panel" aria-labelledby="mine-h">
        <div className="panel-head">
          <h2 id="mine-h">Your recent activity</h2>
          <span className="meta">your entries among the latest 15 audit events</span>
        </div>
        {overview.ok ? (
          <AuditList entries={mine} />
        ) : (
          <p className="empty">Activity unavailable: {overview.message}</p>
        )}
      </section>
    </>
  );
}
