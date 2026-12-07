"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

/** Re-fetches server data every `seconds` while the tab is visible.
 *  Pauses in background tabs so an idle dashboard doesn't load the cluster. */
export function AutoRefresh({ seconds = 5 }: { seconds?: number }) {
  const router = useRouter();
  useEffect(() => {
    const tick = () => {
      if (document.visibilityState === "visible") router.refresh();
    };
    const id = setInterval(tick, seconds * 1000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [router, seconds]);
  return null;
}

/** "live · updated 4s ago"; turns into a warning when data is older than `staleAfter`. */
export function Freshness({ iso, staleAfter = 30 }: { iso: string; staleAfter?: number }) {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  if (now === null) return <span className="live">updated just now</span>;
  const age = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  const stale = age > staleAfter;
  return (
    <span className={stale ? "live stale" : "live"} role={stale ? "status" : undefined}>
      {stale ? `data is ${age}s old (refresh paused or API slow)` : `live · updated ${age}s ago`}
    </span>
  );
}

/** A command with a copy button: the CLI fallback for every dashboard action. */
export function CopyCommand({ command }: { command: string }) {
  const [copied, setCopied] = useState<"idle" | "ok" | "fail">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(command);
      setCopied("ok");
    } catch {
      setCopied("fail");
    }
    setTimeout(() => setCopied("idle"), 2000);
  }
  return (
    <div className="command">
      <code>{command}</code>
      <button type="button" className="copy" onClick={copy} aria-label={`Copy command: ${command}`}>
        {copied === "ok" ? "Copied" : copied === "fail" ? "Failed" : "Copy"}
      </button>
      <span className="sr-only" aria-live="polite">
        {copied === "ok" ? "Command copied to clipboard" : ""}
      </span>
    </div>
  );
}
