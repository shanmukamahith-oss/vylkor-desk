export type Mode = "supervisor" | "technician" | "kiosk";
export type Page = "console" | "executions" | "analytics" | "inbox";
export type Scenario = "golden" | "escalation";
export type SessionStatus =
  | "ready"
  | "active"
  | "completed"
  | "escalated"
  | "supervisor"
  | "resolved";
export type TranscriptLine = {
  id: string;
  speaker: "caller" | "agent" | "system" | "supervisor";
  text: string;
  time: string;
};
export type Receipt = {
  name?: string;
  provider?: string;
  success?: boolean;
  status?: string;
  mode?: string;
  externalId?: string | number;
  proofUrl?: string;
  timestamp?: string;
  data?: Record<string, unknown>;
  error?: string;
  confirmation?: string;
  steps?: Receipt[];
};
export type HandoffItem = {
  ref: string;
  sessionId: string;
  status: "waiting" | "taken" | "resolved";
  createdAt: string;
  updatedAt: string;
  summary: string;
  risks: { kind: string; detail: string }[];
  mode: "live" | "sandbox";
  route?: string;
  dispatches?: Receipt[];
};
export type SupervisorDetail = { item: HandoffItem; session: Session };
export type ConnectorState = {
  id: string;
  label: string;
  status: "verified" | "configured" | "unavailable";
  detail?: string;
  verifiedAt?: string;
};
export type ConnectorReport = {
  connectors: ConnectorState[];
  judgeLive: boolean;
  proofLinks?: {
    sheet?: string;
    slides?: string;
    doc?: string;
    folder?: string;
  };
};
export type VoiceToolSignal = {
  type: "tool_started" | "tool_completed";
  name: string;
  callId: string;
  status?: string;
  externalId?: string | null;
  timestamp?: string;
};
export type ToolAction = Receipt & {
  callId?: string;
  id: string;
  tool: string;
  provider: string;
  label: string;
  status: string;
  mode: string;
  startedAt?: string;
  finishedAt?: string;
  payload: { arguments?: unknown; result?: Receipt & Record<string, unknown> };
  time: string;
};
export type Session = {
  id: string;
  createdAt: string;
  updatedAt: string;
  revision?: number;
  judge?: boolean;
  escalation?: {
    id?: string;
    reference?: string;
    ref?: string;
    route?: string;
    reason?: string;
    confirmation?: string;
    dispatches?: Receipt[];
  };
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
    sessionId?: string;
    operatorKey?: string;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const headers = new Headers();
  if (options.data !== undefined)
    headers.set("Content-Type", "application/json");
  if (options.token) headers.set("X-Session-Token", options.token);
  if (options.sessionId) headers.set("X-Session-Id", options.sessionId);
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
export function saveCredentials(
  value: Credentials,
  storage: Storage = sessionStorage,
) {
  try {
    storage.setItem(storageKey, JSON.stringify(value));
    return true;
  } catch {
    return false;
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
  resolved: "Resolved",
};
