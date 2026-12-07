import "server-only"; // build fails if a Client Component ever imports this file

import { cookies } from "next/headers";
import { cache } from "react";

const BASE = process.env.SHIPCTL_API_URL ?? "http://127.0.0.1:8787";
export const SESSION_COOKIE = "shipctl_session";

export type Me = { username: string; roles: string[]; can: string[] };

export async function getToken(): Promise<string | null> {
  return (await cookies()).get(SESSION_COOKIE)?.value ?? null;
}

/** Who is signed in (null = nobody / expired). Verified by the API on every
 *  request; memoized per render so several components can ask cheaply. */
export const getMe = cache(async (): Promise<Me | null> => {
  const token = await getToken();
  if (!token) return null;
  try {
    const res = await fetch(`${BASE}/api/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    return res.ok ? ((await res.json()) as Me) : null;
  } catch {
    return null;
  }
});

export async function setSessionCookie(token: string, expiresAt: string) {
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true, // not readable by page JavaScript (XSS can't steal it)
    // 'lax' (per the Next.js auth guide): cross-site POSTs, which is every action,
    // never carry it. 'strict' would also drop it on links opened from Slack/email.
    sameSite: "lax",
    // Browsers treat http://127.0.0.1 / localhost as secure, so this works locally too.
    secure: process.env.SHIPCTL_COOKIE_INSECURE !== "1",
    expires: new Date(expiresAt),
    path: "/",
  });
}

export async function clearSessionCookie() {
  (await cookies()).delete(SESSION_COOKIE);
}
