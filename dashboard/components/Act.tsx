import Link from "next/link";

import type { Me } from "@/lib/session";

import { ActionButton } from "./ActionButton";
import { CopyCommand } from "./client";

type Props = React.ComponentProps<typeof ActionButton> & {
  me: Me | null;
  /** Permission name in the RBAC policy that this action needs. */
  perm: string;
  /** Extra reason the signed-in user can't do it (e.g. separation of duties). */
  blockedReason?: string | null;
  /** Where to come back to after signing in. */
  returnTo: string;
};

/** Renders the right control for WHO is looking:
 *  - not signed in      → "Sign in to …" + the CLI command as a fallback
 *  - lacks permission   → disabled button + the reason (never a mystery grey button)
 *  - blocked by a rule  → disabled button + the rule
 *  - allowed            → button with a confirmation dialog
 *  The API enforces all of this again; the UI only explains it up front. */
export function Act({ me, perm, blockedReason, returnTo, ...button }: Props) {
  if (!me) {
    return (
      <div className="act">
        <Link className="btn btn-neutral" href={`/login?next=${encodeURIComponent(returnTo)}`}>
          Sign in to {button.label.toLowerCase()}
        </Link>
        <details className="fallback">
          <summary>Or run it in a terminal</summary>
          <CopyCommand command={button.command} />
        </details>
      </div>
    );
  }
  const reason = !me.can.includes(perm)
    ? `Your account (${me.username}) doesn't have permission to ${perm}.`
    : blockedReason;
  if (reason) {
    const id = `why-${perm}-${button.label.replace(/\W+/g, "-")}`;
    return (
      <div className="act">
        <button type="button" className={`btn btn-${button.tone ?? "primary"}`} disabled aria-describedby={id}>
          {button.label}
        </button>
        <span id={id} className="why">
          {reason}
        </span>
      </div>
    );
  }
  return (
    <div className="act">
      <ActionButton {...button} />
    </div>
  );
}
