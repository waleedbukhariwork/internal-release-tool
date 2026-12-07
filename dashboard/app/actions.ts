"use server";

// Server Actions are public HTTP endpoints: never trust the caller. Every action
// re-reads the session cookie, and the Python API re-checks identity AND permission
// (RBAC + separation of duties) before anything runs.

import { redirect } from "next/navigation";

import { post } from "@/lib/api";
import { clearSessionCookie, getToken, setSessionCookie } from "@/lib/session";

export type FormState = { error: string | null };

/** Only same-site paths: blocks open redirects like ?next=https://evil.example */
function safeNext(raw: FormDataEntryValue | null): string {
  const next = typeof raw === "string" ? raw : "/";
  return next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\") ? next : "/";
}

export async function login(_prev: FormState, form: FormData): Promise<FormState> {
  const username = String(form.get("username") ?? "").trim().toLowerCase();
  const password = String(form.get("password") ?? "");
  if (!username || !password) return { error: "Enter your username and password." };
  const res = await post<{ token: string; expires_at: string }>("/api/auth/login", { username, password });
  if (!res.ok) return { error: res.message };
  await setSessionCookie(res.data.token, res.data.expires_at);
  redirect(safeNext(form.get("next")));
}

export async function logout(): Promise<void> {
  const token = await getToken();
  if (token) await post("/api/auth/logout", {}, token);
  await clearSessionCookie();
  redirect("/");
}

const ACTIONS = new Set(["rollout", "approve", "rollback", "pause", "verify"]);

export async function runAction(_prev: FormState, form: FormData): Promise<FormState> {
  const token = await getToken();
  if (!token) return { error: "Your session has ended. Sign in again." };
  const action = String(form.get("action") ?? "");
  if (!ACTIONS.has(action)) return { error: "Unknown action." };
  const body = {
    version: form.get("version") ? String(form.get("version")) : null,
    silo: form.get("silo") ? String(form.get("silo")) : null,
    all: form.get("all") === "true",
  };
  const res = await post<{ job_id: number }>(`/api/actions/${action}`, body, token);
  if (!res.ok) {
    if (res.status === 401) await clearSessionCookie();
    return { error: res.message };
  }
  redirect(`/jobs/${res.data.job_id}`);
}
