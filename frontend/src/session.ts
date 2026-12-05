export type Mode = "supervisor" | "technician" | "kiosk";
export type Page = "console" | "executions" | "analytics";
export type Scenario = "golden" | "escalation";
export type SessionStatus =
  | "ready"
  | "active"
  | "completed"
  | "escalated"
  | "supervisor";
export type TranscriptLine = {
  id: string;
  speaker: "caller" | "agent" | "system" | "supervisor";
  text: string;
  time: string;
};
export type ToolAction = {
  id: string;
  tool: string;
  provider: string;
  label: string;
  status: string;
  mode: string;
  payload: unknown;
  time: string;
};
export type Session = {
  id: string;
  createdAt: string;
  updatedAt: string;
  status: SessionStatus;
  scenario: Scenario | null;
  mode: "sandbox" | "live";
  dialect: string;
  transcript: TranscriptLine[];
  actions: ToolAction[];
  risks: { kind: string; detail: string; time: string }[];
  interruptions: number;
  latencyMs: number | null;
  metrics: {
    calls: number;
    completed: number;
    firstContactFixPct: number | null;
    avgLatencyMs: number | null;
  };
  summary: string;
};
export type Credentials = { id: string; token: string };
export type Health = {
  ok: boolean;
  storage: string;
  voice: "configured" | "unconfigured";
  connectors: "sandbox" | "configured";
};
export type Deck = {
  title: string;
  slides: { title: string; bullets: string[] }[];
};

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function request<T>(
  url: string,
  options: {
    method?: string;
    data?: unknown;
    token?: string;
    operatorKey?: string;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const headers = new Headers();
  if (options.data !== undefined)
    headers.set("Content-Type", "application/json");
  if (options.token) headers.set("X-Session-Token", options.token);
  if (options.operatorKey) headers.set("X-Live-Key", options.operatorKey);
  const response = await fetch(url, {
    method: options.method || (options.data === undefined ? "GET" : "POST"),
    headers,
    body: options.data === undefined ? undefined : JSON.stringify(options.data),
    signal: options.signal,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new ApiError(
      response.status,
      typeof data.detail === "string"
        ? data.detail
        : "Request failed (" + response.status + ").",
    );
  }
  return response.json() as Promise<T>;
}

const storageKey = "vylkor.current-session";
export function savedCredentials(): Credentials | null {
  try {
    const data = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    return typeof data?.id === "string" && typeof data?.token === "string"
      ? data
      : null;
  } catch {
    return null;
  }
}
export function saveCredentials(value: Credentials) {
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(value));
  } catch {
    /* Session remains usable in this tab. */
  }
}
export function sessionUrl(id: string, suffix = "") {
  return "/api/sessions/" + encodeURIComponent(id) + suffix;
}
export function clockTime(time: string) {
  const date = new Date(time);
  return Number.isNaN(date.getTime())
    ? "—"
    : date.toLocaleTimeString("en-GB", {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
}
export const statusNames: Record<SessionStatus, string> = {
  ready: "Standby",
  active: "In session",
  completed: "Completed",
  escalated: "Escalated",
  supervisor: "Supervisor",
};
