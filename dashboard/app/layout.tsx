import type { Metadata, Viewport } from "next";
import Link from "next/link";

import { Nav } from "@/components/Nav";
import { getMe } from "@/lib/session";

import { logout } from "./actions";
import { body, display, mono } from "./fonts";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "shipctl", template: "%s · shipctl" },
  description: "Release status and actions across isolated customer silos",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: dark)", color: "#0f1922" },
    { media: "(prefers-color-scheme: light)", color: "#faf6ed" },
  ],
};

/** Signal flag P ("Blue Peter": about to sail). The brand mark and the favicon. */
function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect x="1" y="1" width="30" height="30" rx="3" fill="#0A4DA8" />
      <rect x="10" y="10" width="12" height="12" fill="#F5F3EC" />
    </svg>
  );
}

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const me = await getMe();
  return (
    <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable}`}>
      <body>
        <a className="skip-link" href="#main">
          Skip to content
        </a>
        <header className="topbar">
          <div className="topbar-inner">
            <Link href="/" className="brand" aria-label="shipctl home">
              <BrandMark />
              <span className="brand-word">SHIPCTL</span>
            </Link>
            <Nav signedIn={!!me} />
            <div className="who">
              {me ? (
                <>
                  <span className="who-text">
                    Signed in as <Link href="/me">{me.username}</Link>
                  </span>
                  <span className="roles" aria-label="Your roles">
                    {me.roles.length ? (
                      me.roles.map((r) => (
                        <span key={r} className="chip chip-signal">
                          {r}
                        </span>
                      ))
                    ) : (
                      <span className="chip">view only</span>
                    )}
                  </span>
                  <form action={logout}>
                    <button type="submit" className="btn btn-neutral btn-small">
                      Sign out
                    </button>
                  </form>
                </>
              ) : (
                <>
                  <span className="who-text">Viewing without an account</span>
                  <Link href="/login" className="btn btn-primary btn-small">
                    Sign in
                  </Link>
                </>
              )}
            </div>
          </div>
        </header>
        <main id="main">{children}</main>
      </body>
    </html>
  );
}
