// Content-Security-Policy with a fresh nonce per request (Next.js 16 CSP guide).
// Next.js reads the nonce from the request's CSP header and stamps it on its own
// scripts and styles, so anything injected without the nonce (e.g. an XSS payload)
// is refused by the browser. No 'unsafe-inline' for scripts.
import { NextResponse, type NextRequest } from "next/server";

export function buildCsp(nonce: string, opts: { dev: boolean; https: boolean }): string {
  return [
    "default-src 'self'",
    // 'strict-dynamic': scripts loaded by a nonce'd script are trusted; nothing else is.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${opts.dev ? " 'unsafe-eval'" : ""}`,
    // Dev needs 'unsafe-inline' styles for hot reload (per the guide); production uses the nonce.
    `style-src 'self' ${opts.dev ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'", // the browser only talks to this origin; the API is server-side
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'", // forms (sign-in, actions) can't post anywhere else
    "frame-ancestors 'none'", // no clickjacking: the console can't be framed
    // Only over HTTPS: on http://127.0.0.1 it would rewrite our own asset URLs to https.
    ...(opts.https ? ["upgrade-insecure-requests"] : []),
  ].join("; ");
}

export function proxy(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  const csp = buildCsp(nonce, {
    dev: process.env.NODE_ENV === "development",
    https: request.nextUrl.protocol === "https:" || request.headers.get("x-forwarded-proto") === "https",
  });

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp); // Next.js extracts the nonce from here

  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = {
  matcher: [
    {
      // Pages only: static assets and prefetches don't need (or get) a nonce.
      source: "/((?!api|_next/static|_next/image|favicon.ico).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
