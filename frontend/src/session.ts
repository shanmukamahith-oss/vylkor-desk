export type Role = "customer" | "technician" | "supervisor" | "admin";
export type PhoneChannels = { hotline: string | null; indiaHotline?: string | null; indiaSipUri?: string | null; urgentContactAvailable?: boolean };
export type User = {
  role?: Role;
  uid: string;
  email: string;
  name: string;
  isSupervisor?: boolean;
};
export type Address = {
  line1: string;
  street: string;
  landmark: string;
  city: string;
  state: string;
  pincode: string;
};
export type Coordinates = { lat: number; lng: number };
export type Profile = {
  uid?: string;
  email?: string;
  name: string;
  phone: string;
  address: Address;
  location: Coordinates | null;
};
export type Account = {
  user: User | null;
  profile: Profile | null;
  isSupervisor?: boolean;
  csrfToken: string;
  nonce: string;
  clientId: string;
};
export type StaffUpdate = {ticketId: string; reference: string; team: string; status: string; message: string; createdAt: string; emailStatus: "accepted" | "pending"};
export type RecordItem = {
  staffUpdates?: StaffUpdate[];
  id?: string;
  kind?: string;
  ticketId?: string;
  reference?: string;
  state?: string;
  status?: string;
  callerConnected?: boolean;
  appliance?: string;
  category?: string;
  slot?: string;
  queue?: string;
  route?: string;
  latestUpdate?: string;
  updatedAt?: string;
  createdAt?: string;
};
export type Records = {
  tickets: RecordItem[];
  bookings: RecordItem[];
  escalations: RecordItem[];
};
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
  externalId?: string | number;
  proofUrl?: string;
  timestamp?: string;
  data?: Record<string, unknown>;
  error?: string;
  confirmation?: string;
  steps?: Receipt[];
};
export type ToolAction = Receipt & {
  id: string;
  tool: string;
  provider: string;
  label: string;
  status: string;
  mode: string;
  startedAt?: string;
  finishedAt?: string;
  payload: { result?: Receipt & Record<string, unknown> };
  time: string;
};
export type Session = {
  id: string;
  customerCallEnded?: boolean;
  revision?: number;
  updatedAt: string;
  status: string;
  transcript: TranscriptLine[];
  actions: ToolAction[];
  summary?: string;
  escalation?: Pick<
    RecordItem,
    "reference" | "status" | "callerConnected" | "route"
  > & { ref?: string };
  modelFirstByteMs?: number | null;
  workspaceToolMs?: number | null;
  agent_state?: string;
  sourceChannel?: string;
  serviceMenu?: { option: string; label: string; appliance?: string };
  handoffOffer?: { active: boolean; reason?: string };
  priorityContact?: { priority: "urgent"; reference: string; queue: string; zendeskTicketId?: string | number;
    alertAccepted?: boolean; customerAlertAccepted?: boolean };
};
export type Access = { id: string; token: string };
export type HandoffItem = {
  priority?: string;
  reason?: string;
  callerConnected?: boolean;
  ref: string;
  callbackPhone?: string;
  sessionId: string;
  status: string;
  route?: string;
  summary: string;
  updatedAt: string;
  risks?: { detail: string }[];
  dispatches?: Receipt[];
};
export type SupervisorDetail = { item: HandoffItem; session: Session; canEmail: boolean; updates: StaffUpdate[] };

let csrf = "";
export function rememberCsrf(value: string) {
  csrf = value;
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function request<T>(
  path: string,
  options: {
    method?: string;
    data?: unknown;
    token?: string;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const method =
    options.method || (options.data === undefined ? "GET" : "POST");
  const headers = new Headers({ Accept: "application/json" });
  if (method !== "GET" && method !== "HEAD") headers.set("X-CSRF-Token", csrf);
  if (options.token) headers.set("X-Session-Token", options.token);
  if (options.data !== undefined)
    headers.set("Content-Type", "application/json");
  const response = await fetch(path, {
    method,
    headers,
    signal: options.signal,
    credentials: "same-origin",
    cache: "no-store",
    body: options.data === undefined ? undefined : JSON.stringify(options.data),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    let message =
      typeof result.detail === "string"
        ? result.detail
        : "The request could not be completed.";
    if (Array.isArray(result.detail) && result.detail[0]?.msg) {
      const field = result.detail[0].loc?.at(-1);
      message =
        (typeof field === "string" ? field + " – " : "") + result.detail[0].msg;
    }
    if (response.status === 401 && !path.startsWith("/api/auth/"))
      window.dispatchEvent(new Event("vylkor-session-expired"));
    throw new ApiError(response.status, message);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function sessionUrl(id: string, suffix = "") {
  return "/api/sessions/" + encodeURIComponent(id) + suffix;
}
export function errorMessage(e: unknown) {
  return e instanceof Error ? e.message : "Please try again.";
}
export function clockTime(value: string) {
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
    : "";
}
export function visitTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
        timeZone: "Asia/Kolkata",
      }).format(date) + " IST"
    : value;
}
export async function readAccount(signal?: AbortSignal) {
  const data = await request<Account>("/api/me", { signal });
  if (!signal?.aborted) rememberCsrf(data.csrfToken);
  return data;
}

export async function readEvents<T>(
  path: string,
  signal: AbortSignal,
  update: (value: T) => boolean | void,
  token?: string,
) {
  const headers = new Headers({ Accept: "text/event-stream" });
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(path, {
    headers,
    signal,
    cache: "no-store",
    credentials: "same-origin",
  });
  if (!response.ok)
    throw new ApiError(response.status, "Could not connect to live updates.");
  if (!response.body)
    throw new Error("This browser cannot stream live updates.");
  const reader = response.body.getReader(),
    decoder = new TextDecoder();
  let pending = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      pending += decoder.decode(value, { stream: true }).replace(/\r/g, "");
      let boundary = pending.indexOf("\n\n");
      while (boundary >= 0) {
        const block = pending.slice(0, boundary);
        pending = pending.slice(boundary + 2);
        const data = block
          .split("\n")
          .filter((s) => s.startsWith("data:"))
          .map((s) => s.slice(5).trimStart())
          .join("\n");
        if (data && update(JSON.parse(data) as T) === false) return;
        boundary = pending.indexOf("\n\n");
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
