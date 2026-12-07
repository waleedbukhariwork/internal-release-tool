// Every state = signal flag + word + colour. Never colour alone: colour-blind users,
// greyscale printouts and screen readers all get the same meaning from the word.
// Flag choices (International Code of Signals) are explained in app/globals.css.

export type Tone = "ok" | "warn" | "bad" | "busy" | "revert" | "idle";

const STATES: Record<string, { label: string; tone: Tone }> = {
  // silo states
  HEALTHY: { label: "Healthy", tone: "ok" },
  DEGRADED: { label: "Degraded", tone: "warn" },
  MISSING: { label: "Missing", tone: "bad" },
  FAILED: { label: "Failed", tone: "bad" },
  PENDING: { label: "Pending", tone: "idle" },
  DEPLOYING: { label: "Deploying", tone: "busy" },
  VERIFYING: { label: "Verifying", tone: "busy" },
  ROLLING_BACK: { label: "Rolling back", tone: "revert" },
  ROLLED_BACK: { label: "Rolled back", tone: "revert" },
  UNKNOWN: { label: "Unknown", tone: "idle" },
  // release states
  RUNNING: { label: "Rolling out", tone: "busy" },
  AWAITING_APPROVAL: { label: "Awaiting approval", tone: "warn" },
  PAUSED: { label: "Paused", tone: "idle" },
  HALTED: { label: "Halted", tone: "bad" },
  SUCCEEDED: { label: "Succeeded", tone: "ok" },
  INTERRUPTED: { label: "Interrupted", tone: "warn" },
};

export function toneOf(state: string): Tone {
  return STATES[state]?.tone ?? "idle";
}

/** A signal flag. Decorative: the word next to it carries the meaning. */
export function Flag({ tone, live = false }: { tone: Tone; live?: boolean }) {
  return <span aria-hidden="true" className={`flag flag-${tone}${live && tone === "busy" ? " flag-live" : ""}`} />;
}

export function StatusBadge({ state }: { state: string }) {
  const s = STATES[state] ?? { label: state, tone: "idle" as Tone };
  return (
    <span className={`badge tone-${s.tone}`}>
      <Flag tone={s.tone} live />
      {s.label}
    </span>
  );
}

export function CheckMark({ passed }: { passed: boolean }) {
  return passed ? (
    <span className="pass">
      <Flag tone="ok" />
      Pass
    </span>
  ) : (
    <span className="fail">
      <Flag tone="bad" />
      Fail
    </span>
  );
}

export function fmtTime(iso: string | null): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return d.toLocaleString("en-GB", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
    timeZone: "UTC", timeZoneName: "short",
  });
}

/** Short form for dense lists: "03 Dec 10:53". */
export function fmtShort(iso: string | null): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("en-GB", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
  });
}
