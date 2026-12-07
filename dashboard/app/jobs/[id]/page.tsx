import Link from "next/link";
import { notFound, redirect } from "next/navigation";

import { ApiDown } from "@/components/blocks";
import { AutoRefresh } from "@/components/client";
import { Flag, StatusBadge, fmtTime, type Tone } from "@/components/Status";
import { getJob } from "@/lib/api";
import { getToken } from "@/lib/session";

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  return { title: `Job #${(await params).id}` };
}

const NEXT_STEP: Record<string, { text: string; tone: Tone }> = {
  SUCCEEDED: { text: "Done. Check the overview for the new state.", tone: "ok" },
  FAILED: { text: "The command stopped with an error. Read the output: a halted release is safe, untouched silos were not changed.", tone: "bad" },
  INTERRUPTED: { text: "The API restarted while this ran. Re-run the same action: every step is idempotent.", tone: "warn" },
};

export default async function JobPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  const token = await getToken();
  if (!token) redirect(`/login?next=/jobs/${id}`);
  const res = await getJob(Number(id), token);
  if (!res.ok) {
    if (res.status === 404) notFound();
    if (res.status === 401) redirect(`/login?next=/jobs/${id}`);
    return <ApiDown message={res.message} status={res.status} />;
  }
  const j = res.data;
  const running = j.status === "RUNNING";
  const next = NEXT_STEP[j.status];

  return (
    <>
      {running && <AutoRefresh seconds={2} />}
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link href="/">Overview</Link> <span aria-hidden="true">/</span> <span>Job #{j.id}</span>
      </nav>
      <header className="page-head">
        <p className="kicker">JOB #{j.id}</p>
        <h1>
          {j.action} <StatusBadge state={running ? "DEPLOYING" : j.status} />
        </h1>
        <p className="meta">
          <span>Run by {j.actor}</span>
          <span>started {fmtTime(j.started_at)}</span>
          {j.finished_at && <span>finished {fmtTime(j.finished_at)}</span>}
          {j.exit_code !== null && <span>exit code {j.exit_code}</span>}
        </p>
      </header>

      <p role="status" aria-live="polite" className={`verdict ${next ? `t-${next.tone}` : "muted"}`}>
        <Flag tone={running ? "busy" : next?.tone ?? "idle"} live />
        {running ? "Running… this page updates every 2 seconds." : next?.text}
      </p>

      <section className="terminal" aria-labelledby="out-h">
        <div className="terminal-bar">
          <code id="out-h">{j.argv}</code>
          <span>{running ? "streaming" : `exit ${j.exit_code ?? "–"}`}</span>
        </div>
        <pre className="log log-tall" tabIndex={0}>
          {j.output || (running ? "Waiting for output…" : "(no output)")}
        </pre>
      </section>

      <Link href="/">← Back to overview</Link>
    </>
  );
}
