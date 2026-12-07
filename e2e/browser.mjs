// Browser E2E for the shipctl dashboard via the Chrome DevTools Protocol (no extra deps).
// Usage: e2e/run.sh   (seeds an isolated DB, starts API + dashboard, runs this, cleans up)
// Writes screenshots + a throwaway Chrome profile to the work dir given as argv[2].
import { spawn, execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";

const DIR = process.argv[2];
const ROOT = fileURLToPath(new URL("..", import.meta.url));
const BASE = "http://127.0.0.1:3000";
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const creds = JSON.parse(readFileSync(`${DIR}/e2e_creds.json`, "utf8"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
const check = (name, ok, extra = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  · " + extra : ""}`); };

rmSync(`${DIR}/e2e-profile`, { recursive: true, force: true });
const chrome = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--remote-debugging-port=9333",
  `--user-data-dir=${DIR}/e2e-profile`, "about:blank"], { stdio: "ignore" });

let ws, nextId = 1; const pending = new Map(); const waiters = [];
try {
  for (let i = 0; i < 50; i++) { try { await fetch("http://127.0.0.1:9333/json/version"); break; } catch { await sleep(200); } }
  const target = await (await fetch("http://127.0.0.1:9333/json/new?about:blank", { method: "PUT" })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
    else if (msg.method) waiters.filter((w) => w.method === msg.method).forEach((w) => w.resolve(msg));
  };
  const send = (method, params = {}) => new Promise((res) => { const id = nextId++; pending.set(id, res); ws.send(JSON.stringify({ id, method, params })); });
  const once = (method, timeout = 30000) => new Promise((resolve, reject) => {
    const w = { method, resolve: (m) => { waiters.splice(waiters.indexOf(w), 1); resolve(m); } };
    waiters.push(w); setTimeout(() => reject(new Error(`timeout waiting ${method}`)), timeout);
  });
  const evaluate = async (expr) => (await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true })).result?.result?.value;
  const text = () => evaluate("document.body.innerText");
  const violations = [];
  const collectCsp = async (where) => { for (const v of (await evaluate("window.__csp || []")) ?? []) violations.push(`${where}: ${v}`); await evaluate("window.__csp = []"); };
  let current = "/";
  const nav = async (path) => { await collectCsp(current); const loaded = once("Page.loadEventFired"); await send("Page.navigate", { url: BASE + path }); await loaded; await sleep(1200); current = path; };
  const shot = async (name) => { const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(`${DIR}/${name}.png`, Buffer.from(r.result.data, "base64")); };
  const waitFor = async (fn, timeout = 30000) => { const end = Date.now() + timeout; while (Date.now() < end) { if (await evaluate(fn)) return true; await sleep(500); } return false; };
  const fill = (sel, val) => evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); el.value = ${JSON.stringify(val)}; el.dispatchEvent(new Event('input', {bubbles:true})); return true; })()`);
  const clickText = (sel, txt) => evaluate(`(() => { const b = [...document.querySelectorAll(${JSON.stringify(sel)})].find(e => e.innerText.trim().startsWith(${JSON.stringify(txt)})); if (!b) return false; b.click(); return true; })()`);
  const signIn = async (user, pw) => {
    await nav("/login?next=/");
    await fill("#username", user); await fill("#password", pw);
    await clickText("button[type=submit]", "Sign in");
    return waitFor(`document.body.innerText.includes('Signed in as ${user}')`);
  };

  await send("Page.enable"); await send("Runtime.enable"); await send("Network.enable");
  await send("Page.addScriptToEvaluateOnNewDocument", { source:
    "window.__csp = []; document.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || 'inline')));" });
  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 950, deviceScaleFactor: 1, mobile: false });

  // 1. Signed out: actions explain themselves, no live buttons.
  await nav("/");
  let t = await text();
  check("signed-out sees halted banner", t.includes("halted"));
  check("signed-out sees 'Sign in to roll back' instead of a button", t.includes("Sign in to roll back failed silos"));
  await shot("e2e-1-signed-out");

  // 2. Wrong password → generic error, no session.
  await nav("/login?next=/");
  await fill("#username", "software-engineer"); await fill("#password", "definitely-wrong-pw");
  await clickText("button[type=submit]", "Sign in");
  check("wrong password shows generic error", await waitFor(`document.body.innerText.includes('invalid username or password')`));
  await shot("e2e-2-bad-login");

  // 3. Correct sign-in as an operator.
  check("operator can sign in", await signIn("software-engineer", creds["software-engineer"]));
  const cookies = (await send("Network.getCookies", { urls: [BASE] })).result.cookies;
  const c = cookies.find((k) => k.name === "shipctl_session");
  check("session cookie is HttpOnly + Secure + SameSite=Lax", !!c && c.httpOnly && c.secure && c.sameSite === "Lax",
    c ? `httpOnly=${c.httpOnly} secure=${c.secure} sameSite=${c.sameSite}` : "missing");
  check("cookie is not readable by page JS", !(await evaluate("document.cookie")).includes("shipctl_session"));
  t = await text();
  check("operator sees enabled action buttons", t.includes("Roll back failed silos") && t.includes("Re-verify acme"));
  await shot("e2e-3-signed-in");

  // 4. Click → confirmation dialog (Cancel focused by default).
  await clickText("button.btn", "Re-verify acme");
  check("dialog opens", await waitFor("!!document.querySelector('dialog[open]')", 5000));
  check("Cancel is focused by default", (await evaluate("document.activeElement?.innerText")) === "Cancel");
  await shot("e2e-4-dialog");

  // 5. Confirm → job page with live output.
  await clickText("dialog[open] button[type=submit]", "Re-verify acme");
  check("redirected to job page", await waitFor("location.pathname.startsWith('/jobs/')", 15000));
  // Wait for an explicit final state (exit code shown), not just "Running…" disappearing,
  // which also happens if a refresh briefly fails.
  const finished = await waitFor("document.body.innerText.includes('exit code')", 150000);
  check("job finished", finished);
  t = await text();
  check("job output shows the smoke checks", t.includes("readiness"));
  check("job ran as the signed-in user", t.includes("Run by software-engineer"));
  await shot("e2e-5-job");

  // 5b. After a successful re-verify, the overview offers the right next step: Resume.
  await nav("/");
  t = await text();
  check("halted release with no failed silos offers 'Resume release'",
    t.includes("ready to resume") && t.includes("Resume release"));
  await shot("e2e-5b-resume");

  // 6. Separation of duties: alice started the release, so alice can't approve it.
  execFileSync(`${ROOT}.venv/bin/python`, ["-c",
    "from shipctl import state\nwith state.connect() as db:\n    db.execute(\"UPDATE releases SET status='AWAITING_APPROVAL', note='before wave 2' WHERE id=1\"); db.commit()"],
    { env: { ...process.env, SHIPCTL_STATE_DB: `${DIR}/e2e.db` } });
  await clickText("button", "Sign out"); await sleep(1500);
  check("alice can sign in", await signIn("alice", creds.alice));
  await nav("/");
  t = await text();
  check("approve disabled for the release's own starter (SoD)", t.includes("someone else must approve") &&
    (await evaluate("[...document.querySelectorAll('button')].find(b => b.innerText === 'Approve')?.disabled")) === true);
  await shot("e2e-6-sod");

  // 6b. Content-Security-Policy.
  const h1 = (await fetch(BASE + "/")).headers.get("content-security-policy") ?? "";
  const h2 = (await fetch(BASE + "/")).headers.get("content-security-policy") ?? "";
  const nonce = (h) => (h.match(/'nonce-([^']+)'/) ?? [])[1];
  const scriptSrc = h1.split(";").find((d) => d.trim().startsWith("script-src")) ?? "";
  check("CSP header present with a nonce and no 'unsafe-inline' scripts",
    !!nonce(h1) && !scriptSrc.includes("unsafe-inline") && h1.includes("frame-ancestors 'none'"), scriptSrc.trim());
  check("CSP nonce is fresh on every request", !!nonce(h1) && nonce(h1) !== nonce(h2));
  // With 'strict-dynamic', 'self' is ignored: every <script> the SERVER sends needs the nonce.
  // (Scripts later loaded by those trusted scripts are allowed by 'strict-dynamic'.)
  const html = await (await fetch(BASE + "/")).text();
  const tags = html.match(/<script\b[^>]*>/g) ?? [];
  const unnonced = tags.filter((t) => !/\snonce="/.test(t));
  check("every <script> in the server HTML carries the nonce", tags.length > 0 && unnonced.length === 0,
    `${tags.length} tags, ${unnonced.length} without nonce`);
  await collectCsp(current);
  // Classic XSS: attacker-controlled HTML with an inline event handler.
  const injected = await evaluate(`new Promise(r => { const d = document.createElement('div');
    d.innerHTML = '<img src="/does-not-exist.png" onerror="window.__pwned = 1">'; document.body.appendChild(d);
    setTimeout(() => r(window.__pwned === 1), 800); })`);
  const blocked = (await evaluate("window.__csp")) ?? [];
  await evaluate("window.__csp = []");
  check("injected script without nonce is blocked (simulated XSS)", injected === false && blocked.some((v) => v.startsWith("script-src")),
    blocked.join(", "));

  // 7. Plan page: preflight shown before any button.
  await nav("/releases/new?version=v5");
  t = await text();
  check("plan page shows preflight + waves", t.includes("What will happen") && t.includes("canary"));
  await shot("e2e-7-plan");
  await collectCsp(current);
  check("zero CSP violations on every page visited", violations.length === 0, violations.slice(0, 3).join(" | "));
} catch (e) {
  check("script error", false, e.message);
} finally {
  ws?.close(); chrome.kill();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} checks passed`);
  process.exit(failed ? 1 : 0);
}
