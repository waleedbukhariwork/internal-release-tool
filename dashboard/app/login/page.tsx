import { redirect } from "next/navigation";

import { getMe } from "@/lib/session";

import { LoginForm } from "./LoginForm";

export const metadata = { title: "Sign in" };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const { next = "/" } = await searchParams;
  if (await getMe()) redirect("/");
  return (
    <section className="login" aria-labelledby="login-h">
      <div className="login-side">
        <svg className="login-flag" viewBox="0 0 32 32" aria-hidden="true">
          <rect x="1" y="1" width="30" height="30" rx="2" fill="#0A4DA8" />
          <rect x="10" y="10" width="12" height="12" fill="#F5F3EC" />
        </svg>
        <div className="stack">
          <h1 id="login-h">Sign in to shipctl</h1>
          <p>
            Viewing needs no account. Signing in lets you run the release actions your role
            allows: every one is confirmed first and written to the audit log.
          </p>
        </div>
      </div>
      <div className="login-form">
        <h2>Operator sign-in</h2>
        <LoginForm next={next} />
        <p className="hint">
          No account? An admin creates one with <code>shipctl user add &lt;name&gt;</code>.
        </p>
      </div>
    </section>
  );
}
