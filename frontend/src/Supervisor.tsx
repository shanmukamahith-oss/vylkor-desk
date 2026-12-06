import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  BellRing,
  CheckCheck,
  ChevronRight,
  Headphones,
  Inbox,
  LockKeyhole,
  RefreshCw,
  Send,
  Unlock,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import { Modal, SectionTitle } from "./Panels";
import { ReceiptProof } from "./Proof";
import { ApiError, clockTime, request } from "./session";
import type {
  Credentials,
  HandoffItem,
  Session,
  SupervisorDetail,
} from "./session";

type RoleAuth = { operatorKey?: string; token?: string; sessionId?: string };
type InboxResult = { items: HandoffItem[] };
const textOf = (err: unknown) =>
  err instanceof Error ? err.message : "Unable to load handoff information.";
const detailUrl = (ref: string) =>
  "/api/supervisor/escalations/" + encodeURIComponent(ref);

async function watchInbox(
  auth: RoleAuth,
  signal: AbortSignal,
  update: (rows: InboxResult) => void,
) {
  const headers = new Headers({ Accept: "text/event-stream" });
  if (auth.operatorKey) headers.set("X-Live-Key", auth.operatorKey);
  else if (auth.token && auth.sessionId) {
    headers.set("X-Session-Id", auth.sessionId);
    headers.set("X-Session-Token", auth.token);
  }
  const response = await fetch("/api/supervisor/inbox/events", {
    headers,
    signal,
    cache: "no-store",
  });
  if (!response.ok)
    throw new ApiError(
      response.status,
      "Supervisor inbox stream unavailable (" + response.status + ").",
    );
  if (!response.body) throw new Error("Browser streaming is unavailable.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r/g, "");
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const event = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = event
          .split("\n")
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (data) {
          const parsed = JSON.parse(data);
          if (Array.isArray(parsed.items)) update(parsed);
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export function useSupervisorInbox(
  creds: Credentials | null,
  watch: boolean,
  initialRef: string,
) {
  const [teamKey, setTeamKey] = useState("");
  const [selected, setSelected] = useState(initialRef);
  const [counter, setCounter] = useState(0);
  const [network, setNetwork] = useState<
    "idle" | "loading" | "watching" | "reconnecting" | "unavailable"
  >("idle");
  const [data, setData] = useState<{ scope: string; items: HandoffItem[] }>({
    scope: "",
    items: [],
  });
  const [message, setMessage] = useState("");
  const [visible, setVisible] = useState(!document.hidden);
  const [dismissed, setDismissed] = useState("");
  const [sound, setSound] = useState(true);
  const audio = useRef<AudioContext | null>(null);
  const notified = useRef("");
  const scope = teamKey ? "operator" : creds?.id || "";
  const auth: RoleAuth = teamKey
    ? { operatorKey: teamKey }
    : creds
      ? { token: creds.token, sessionId: creds.id }
      : {};
  const armed = watch || Boolean(teamKey);
  const rows = data.scope === scope ? data.items : [];
  const incoming = rows.find(
    (item) => item.status === "waiting" && item.ref !== dismissed,
  );
  useEffect(() => {
    const onChange = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  useEffect(() => {
    if (!armed || !visible || !scope) {
      setNetwork("idle");
      return;
    }
    const ctl = new AbortController();
    let retry = 0;
    let failures = 0;
    const currentAuth: RoleAuth = teamKey
      ? { operatorKey: teamKey }
      : { sessionId: creds?.id, token: creds?.token };
    function update(record: InboxResult) {
      if (!ctl.signal.aborted) {
        setData({ scope, items: record.items });
        setNetwork("watching");
        setMessage("");
        failures = 0;
      }
    }
    async function connect() {
      try {
        setNetwork(failures ? "reconnecting" : "loading");
        update(
          await request<InboxResult>("/api/supervisor/inbox", {
            ...currentAuth,
            signal: ctl.signal,
          }),
        );
        if (ctl.signal.aborted) return;
        await watchInbox(currentAuth, ctl.signal, update);
      } catch (error) {
        if (ctl.signal.aborted) return;
        if (
          error instanceof ApiError &&
          [401, 403, 404].includes(error.status)
        ) {
          setData({ scope, items: [] });
          setNetwork("unavailable");
          setMessage(error.message);
          return;
        }
        failures++;
        setMessage(textOf(error));
      }
      if (!ctl.signal.aborted) {
        setNetwork("reconnecting");
        retry = window.setTimeout(
          connect,
          Math.min(20000, 2000 * Math.max(1, failures)),
        );
      }
    }
    void connect();
    return () => {
      ctl.abort();
      window.clearTimeout(retry);
    };
  }, [armed, visible, scope, teamKey, creds?.id, creds?.token, counter]);
  useEffect(() => {
    if (!sound) return;
    const enable = () => {
      if (!audio.current && window.AudioContext)
        audio.current = new AudioContext();
      void audio.current?.resume().catch(() => {});
    };
    document.addEventListener("pointerdown", enable, { once: true });
    document.addEventListener("keydown", enable, { once: true });
    return () => {
      document.removeEventListener("pointerdown", enable);
      document.removeEventListener("keydown", enable);
    };
  }, [sound]);
  useEffect(
    () => () => {
      void audio.current?.close().catch(() => {});
    },
    [],
  );
  useEffect(() => {
    const signature = scope + "/" + (incoming?.ref || "");
    if (!incoming || notified.current === signature) return;
    notified.current = signature;
    const context = audio.current;
    if (!sound || !visible || !context || context.state !== "running") return;
    [640, 835].forEach((frequency, i) => {
      const oscillator = context.createOscillator(),
        amplitude = context.createGain(),
        from = context.currentTime + i * 0.16;
      oscillator.frequency.value = frequency;
      amplitude.gain.setValueAtTime(0.0001, from);
      amplitude.gain.exponentialRampToValueAtTime(0.05, from + 0.018);
      amplitude.gain.exponentialRampToValueAtTime(0.0001, from + 0.17);
      oscillator.connect(amplitude);
      amplitude.connect(context.destination);
      oscillator.start(from);
      oscillator.stop(from + 0.18);
      oscillator.onended = () => {
        oscillator.disconnect();
        amplitude.disconnect();
      };
    });
  }, [scope, incoming, sound, visible]);
  const refresh = useCallback(() => setCounter((c) => c + 1), []);
  async function unlock(key: string) {
    const result = await request<InboxResult>("/api/supervisor/inbox", {
      operatorKey: key,
    });
    setData({ scope: "operator", items: result.items });
    setMessage("");
    setDismissed("");
    setTeamKey(key);
  }
  function lock() {
    setTeamKey("");
    setSelected("");
    setData({ scope: "", items: [] });
    setDismissed("");
  }
  return {
    auth,
    scope,
    team: Boolean(teamKey),
    rows,
    incoming,
    selected,
    select: setSelected,
    network,
    message,
    refresh,
    unlock,
    lock,
    sound,
    toggleSound: () => setSound((s) => !s),
    dismiss: () => setDismissed(incoming?.ref || ""),
  };
}
type InboxController = ReturnType<typeof useSupervisorInbox>;
function initialRequested(ref: string) {
  return new URLSearchParams(location.search).get("escalation") === ref;
}

export function IncomingHandoff({
  inbox,
  onOpen,
}: {
  inbox: InboxController;
  onOpen: () => void;
}) {
  const item = inbox.incoming;
  if (!item) return null;
  return (
    <div className="incoming-handoff" role="status">
      <BellRing size={19} />
      <div>
        <strong>Incoming warm handoff</strong>
        <span>
          {item.mode === "live" ? "Live call" : "Sandbox call"} · {item.ref}
          {item.route ? " · " + item.route : ""}
        </span>
      </div>
      <button
        className="neutral-btn"
        onClick={() => {
          inbox.select(item.ref);
          onOpen();
        }}
      >
        Open handoff <ArrowRight size={13} />
      </button>
      <button
        className="icon-btn"
        aria-label="Dismiss handoff alert"
        onClick={inbox.dismiss}
      >
        <X size={14} />
      </button>
    </div>
  );
}

export function SupervisorInbox({
  inbox,
  storage,
  onSession,
}: {
  inbox: InboxController;
  storage: string;
  onSession: (s: Session) => void;
}) {
  const { selected, scope, team, rows } = inbox;
  const [login, setLogin] = useState(false),
    [key, setKey] = useState("");
  const [problem, setProblem] = useState(""),
    [loginProblem, setLoginProblem] = useState(""),
    [working, setWorking] = useState(false);
  const [reply, setReply] = useState("");
  const [record, setRecord] = useState<{
    identity: string;
    value: SupervisorDetail;
  } | null>(null);
  const identity = scope + "/" + selected;
  const detail = record?.identity === identity ? record.value : null;
  const auth = inbox.auth;
  const chosen = rows.find((row) => row.ref === selected);
  const stamp = chosen?.updatedAt || "";
  const [detailRetry, setDetailRetry] = useState(0);
  const promptedFor = useRef("");
  useEffect(() => {
    if (!scope || !selected) return;
    const controller = new AbortController();
    setProblem("");
    void request<SupervisorDetail>(detailUrl(selected), {
      operatorKey: auth.operatorKey,
      sessionId: auth.sessionId,
      token: auth.token,
      signal: controller.signal,
    })
      .then((value) => {
        if (!controller.signal.aborted) setRecord({ identity, value });
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setProblem(textOf(err));
          setRecord(null);
          if (
            !team &&
            initialRequested(selected) &&
            err instanceof ApiError &&
            [401, 403, 404].includes(err.status) &&
            promptedFor.current !== selected
          ) {
            promptedFor.current = selected;
            setLogin(true);
          }
        }
      });
    return () => controller.abort();
  }, [
    scope,
    selected,
    identity,
    auth.operatorKey,
    auth.sessionId,
    auth.token,
    stamp,
    detailRetry,
    team,
  ]);
  useEffect(() => {
    setReply("");
  }, [identity]);
  async function loginNow(event: FormEvent) {
    event.preventDefault();
    setWorking(true);
    setLoginProblem("");
    try {
      await inbox.unlock(key.trim());
      setKey("");
      setLogin(false);
    } catch (err) {
      setLoginProblem(textOf(err));
    } finally {
      setWorking(false);
    }
  }
  async function change(action: "takeover" | "message" | "resolve") {
    if (!detail || working) return;
    setWorking(true);
    setProblem("");
    try {
      const value = await request<SupervisorDetail>(
        detailUrl(detail.item.ref) + "/" + action,
        { ...auth, data: action === "message" ? { text: reply.trim() } : {} },
      );
      setRecord({ identity, value });
      onSession(value.session);
      if (action === "message") setReply("");
      inbox.refresh();
    } catch (err) {
      setProblem(textOf(err));
    } finally {
      setWorking(false);
    }
  }
  const active =
    detail?.item.status === "taken" || detail?.session.status === "supervisor";
  return (
    <div className="inbox-workspace">
      <div className="inbox-toolbar">
        <div>
          <span className="scope-icon">
            {team ? <Unlock size={16} /> : <LockKeyhole size={16} />}
          </span>
          <div>
            <strong>
              {team ? "Team supervisor inbox" : "Current call inbox"}
            </strong>
            <small>
              {storage === "firestore" ? "Firestore" : "Session store"} ·{" "}
              {inbox.network === "watching"
                ? "Watching for handoffs"
                : inbox.network === "loading"
                  ? "Connecting"
                  : inbox.network === "reconnecting"
                    ? "Reconnecting"
                    : inbox.network === "unavailable"
                      ? "Unavailable"
                      : "Idle"}
            </small>
          </div>
        </div>
        <div>
          <button
            type="button"
            className="icon-btn"
            aria-label="Refresh inbox"
            onClick={() => {
              inbox.refresh();
              setDetailRetry((v) => v + 1);
            }}
          >
            <RefreshCw size={14} />
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label={
              inbox.sound ? "Mute handoff alerts" : "Enable handoff alerts"
            }
            aria-pressed={inbox.sound}
            onClick={inbox.toggleSound}
          >
            {inbox.sound ? <Volume2 size={15} /> : <VolumeX size={15} />}
          </button>
          <button
            className="neutral-btn"
            onClick={() => {
              if (team) {
                inbox.lock();
                setRecord(null);
              } else {
                setLoginProblem("");
                setLogin(true);
              }
            }}
          >
            {team ? "Lock team inbox" : "Unlock team inbox"}
          </button>
        </div>
      </div>
      {inbox.message && (
        <p role="alert" className="inbox-alert">
          {inbox.message}
        </p>
      )}
      <div className="inbox-grid">
        <section className="panel handoff-queue">
          <SectionTitle
            title="Handoff queue"
            icon={Inbox}
            trailing={<span className="count-label">{rows.length} calls</span>}
          />
          {!rows.length ? (
            <div className="queue-empty">
              <Bell size={21} />
              <strong>
                {inbox.network === "loading"
                  ? "Loading handoffs…"
                  : inbox.network === "unavailable"
                    ? "Inbox unavailable"
                    : "No handoffs in this inbox"}
              </strong>
              <p>
                {team
                  ? "Incoming escalations appear here."
                  : "An escalation from your current session will appear here."}
              </p>
            </div>
          ) : (
            <ol>
              {rows.map((row) => (
                <li key={row.ref}>
                  <button
                    className={row.ref === selected ? "chosen" : ""}
                    onClick={() => inbox.select(row.ref)}
                    aria-pressed={row.ref === selected}
                  >
                    <span>
                      <strong>{row.ref}</strong>
                      <small>
                        {row.route || "Service desk"} · {row.mode}
                      </small>
                    </span>
                    <span className={"queue-badge " + row.status}>
                      {row.status}
                    </span>
                    <ChevronRight size={13} />
                  </button>
                </li>
              ))}
            </ol>
          )}
        </section>
        <section className="panel case-detail">
          <SectionTitle
            title="Call handoff"
            icon={Headphones}
            trailing={
              detail && <span className="count-label">{detail.item.ref}</span>
            }
          />
          {problem && (
            <p className="inbox-alert" role="alert">
              {problem}
              {!team &&
                " Team supervisors can unlock the team inbox for assigned calls."}
            </p>
          )}
          {!detail ? (
            <p className="select-case">
              {selected && !problem
                ? "Loading the handoff…"
                : "Select a handoff to see its authorized transcript and service history."}
            </p>
          ) : (
            <>
              <div className="case-intro">
                <div>
                  <span className={"queue-badge " + detail.item.status}>
                    {detail.item.status}
                  </span>
                  <small>
                    {detail.item.route || "Service desk"} · {detail.item.mode}
                  </small>
                </div>
                <p>{detail.item.summary || detail.session.summary}</p>
              </div>
              {!!detail.item.risks?.length && (
                <ul className="case-risks">
                  {detail.item.risks.map((risk, i) => (
                    <li key={i}>
                      <AlertTriangle size={14} />
                      {risk.detail}
                    </li>
                  ))}
                </ul>
              )}
              {(detail.item.dispatches || []).map((r, i) => (
                <div className="dispatch-proof" key={i}>
                  <strong>
                    {r.name || r.provider} · {r.status}
                  </strong>
                  <ReceiptProof receipt={r} />
                </div>
              ))}
              <div className="case-transcript">
                <h3>Call transcript</h3>
                {detail.session.transcript?.length ? (
                  <ol>
                    {detail.session.transcript.map((line, i) => (
                      <li key={line.id || i}>
                        <div>
                          <strong>{line.speaker}</strong>
                          <time>{clockTime(line.time)}</time>
                        </div>
                        <p>{line.text}</p>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p>No transcript entries yet.</p>
                )}
              </div>
              {detail.item.status === "waiting" && (
                <button
                  className="primary-btn case-action"
                  disabled={working}
                  onClick={() => change("takeover")}
                >
                  <Headphones size={14} />
                  Take over call
                </button>
              )}
              {active && (
                <form
                  className="supervisor-reply"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (reply.trim()) void change("message");
                  }}
                >
                  <label>
                    Supervisor message
                    <input
                      maxLength={1800}
                      value={reply}
                      onChange={(e) => setReply(e.target.value)}
                      placeholder="Reply to the caller"
                    />
                  </label>
                  <div>
                    <button
                      className="primary-btn"
                      disabled={!reply.trim() || working}
                    >
                      <Send size={14} /> Send reply
                    </button>
                    <button
                      type="button"
                      className="neutral-btn"
                      disabled={working}
                      onClick={() => change("resolve")}
                    >
                      <CheckCheck size={14} /> Resolve handoff
                    </button>
                  </div>
                </form>
              )}
            </>
          )}
        </section>
      </div>
      {login && (
        <Modal
          title="Unlock team inbox"
          onClose={() => {
            setLogin(false);
            setKey("");
          }}
        >
          <form className="operator-form" onSubmit={loginNow}>
            <p>
              Enter the supervisor key for this workspace to view escalated
              calls across sessions.
            </p>
            <label>
              Supervisor key
              <input
                autoFocus
                autoComplete="off"
                type="password"
                value={key}
                onChange={(e) => setKey(e.target.value)}
              />
            </label>
            {loginProblem && <p role="alert">{loginProblem}</p>}
            <button className="primary-btn" disabled={working || !key.trim()}>
              <Unlock size={14} /> Unlock inbox
            </button>
          </form>
        </Modal>
      )}
    </div>
  );
}
