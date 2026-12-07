// Server-side client for the shipctl API.
// Server-only: the browser never talks to the API directly, and tokens never reach it.
import "server-only";

const BASE = process.env.SHIPCTL_API_URL ?? "http://127.0.0.1:8787";

export type SiloRow = {
  silo: string;
  tenant: string;
  wave: number;
  region: string;
  recorded_version: string | null;
  live_version: string | null;
  state: string;
  observed_health: string;
  drift: boolean;
  updated_at: string | null;
};

export type Release = {
  id: number;
  version: string;
  status: string;
  actor: string;
  started_at: string;
  updated_at: string;
  note: string | null;
};

export type AuditEntry = {
  id: number;
  ts: string;
  actor: string;
  action: string;
  silo: string | null;
  detail: string | null;
};

export type SmokeResult = {
  id: number;
  release_id: number | null;
  silo: string;
  version: string;
  context: string;
  check_name: string;
  passed: number;
  ms: number | null;
  attempts: number | null;
  detail: string | null;
  ts: string;
};

export type Action = {
  kind: "approval" | "halted" | "paused" | "running" | "busy";
  release_id: number;
  version: string;
  started_by: string;
  failed_silos?: string[];
  title: string;
  detail: string;
  command: string | null;
  alternatives?: string[];
};

export type Cluster = { ok: boolean; error: string | null };

export type Overview = {
  generated_at: string;
  cluster: Cluster;
  silos: SiloRow[];
  unmanaged_namespaces: string[];
  releases: Release[];
  audit: AuditEntry[];
  action_needed: Action | null;
};

export type ReleaseDetail = {
  release: Release;
  action_needed: Action | null;
  timeline: AuditEntry[];
  waves: {
    wave: number;
    silos: {
      silo: string;
      tenant: string;
      touched: boolean;
      events: AuditEntry[];
      smoke: SmokeResult[];
    }[];
  }[];
};

export type SiloDetail = {
  silo: SiloRow;
  previous_version: string | null;
  cluster: Cluster;
  events: AuditEntry[];
  smoke: SmokeResult[];
  log_error_lines: string[];
};

/** Result type instead of throwing: pages render "API down" / "not found" states
 *  themselves (production builds hide thrown server errors from the UI). */
export type ApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; status: number | null; message: string };

async function get<T>(path: string, headers?: Record<string, string>): Promise<ApiResult<T>> {
  try {
    const res = await fetch(`${BASE}${path}`, {
      headers,
      cache: "no-store", // live operational data: never serve a cached copy
      signal: AbortSignal.timeout(15_000),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      return { ok: false, status: res.status, message: body.detail ?? res.statusText };
    }
    return { ok: true, data: (await res.json()) as T };
  } catch (e) {
    return {
      ok: false,
      status: null,
      message: `Cannot reach the shipctl API at ${BASE} (${e instanceof Error ? e.message : String(e)})`,
    };
  }
}

export type Plan = {
  version: string;
  can_start: boolean;
  blocker: string | null;
  preflight_problems: string[];
  waves: { wave: number; silos: { silo: string; from: string | null; to: string; action: string }[] }[];
  gates: string[];
  human_next_step: string;
};

export type Job = {
  id: number;
  action: string;
  argv: string;
  actor: string;
  status: "RUNNING" | "SUCCEEDED" | "FAILED" | "INTERRUPTED";
  exit_code: number | null;
  output: string;
  started_at: string;
  finished_at: string | null;
};

export const getOverview = () => get<Overview>("/api/overview");
export const getPlan = (version: string) => get<Plan>(`/api/plan/${encodeURIComponent(version)}`);
export const getJob = (id: number, token: string) =>
  get<Job>(`/api/jobs/${id}`, { Authorization: `Bearer ${token}` });

/** POST to the API (server-side only). Returns parsed JSON or a readable error. */
export async function post<T>(path: string, body: unknown, token?: string): Promise<ApiResult<T>> {
  try {
    const res = await fetch(`${BASE}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(body),
      cache: "no-store",
      signal: AbortSignal.timeout(15_000),
    });
    const data = res.status === 204 ? {} : await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : res.statusText;
      return { ok: false, status: res.status, message: detail };
    }
    return { ok: true, data: data as T };
  } catch (e) {
    return { ok: false, status: null, message: `Cannot reach the shipctl API (${e instanceof Error ? e.message : e})` };
  }
}
export const getRelease = (id: number) => get<ReleaseDetail>(`/api/releases/${id}`);
export const getSilo = (name: string) =>
  get<SiloDetail>(`/api/silos/${encodeURIComponent(name)}`);
