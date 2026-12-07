"use client";

import { useActionState, useRef } from "react";

import { runAction, type FormState } from "@/app/actions";

type Props = {
  action: "rollout" | "approve" | "rollback" | "pause" | "verify";
  label: string;
  /** Dialog content: what will happen, in plain words. */
  title: string;
  impact: string[];
  command: string;
  tone?: "primary" | "danger" | "neutral";
  fields?: Record<string, string>;
};

/** A button that opens a confirmation dialog, then runs the action as a job.
 *  Native <dialog>: focus is trapped, Esc closes, the page behind is inert. */
export function ActionButton({ action, label, title, impact, command, tone = "primary", fields = {} }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [state, formAction, pending] = useActionState<FormState, FormData>(runAction, { error: null });
  const titleId = `dlg-${action}-${label.replace(/\W+/g, "-")}`;
  const danger = tone === "danger";

  return (
    <>
      <button type="button" className={`btn btn-${tone}`} onClick={() => dialog.current?.showModal()}>
        {label}
      </button>
      <dialog ref={dialog} aria-labelledby={titleId} className="dialog">
        <div className={`dialog-tape${danger ? " danger" : ""}`} aria-hidden="true" />
        <form action={formAction}>
          <h2 id={titleId}>{title}</h2>
          <ol className="impact">
            {impact.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ol>
          <p className="dialog-runs">
            Runs <code>{command}</code> as you. It is recorded in the audit log.
          </p>
          <input type="hidden" name="action" value={action} />
          {Object.entries(fields).map(([k, v]) => (
            <input key={k} type="hidden" name={k} value={v} />
          ))}
          {state.error && (
            <p className="form-error" role="alert">
              {state.error}
            </p>
          )}
          <div className="dialog-actions">
            {/* Cancel first and focused by default: the safe choice is the easy one. */}
            <button type="button" className="btn btn-neutral" autoFocus onClick={() => dialog.current?.close()}>
              Cancel
            </button>
            <button type="submit" className={`btn btn-${danger ? "danger" : "primary"}`}
              disabled={pending} aria-busy={pending}>
              {pending ? "Starting…" : label}
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
}
