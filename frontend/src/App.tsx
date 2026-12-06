import { useEffect, useRef, useState } from "react";
import {
  Activity,
  AudioLines,
  ChartNoAxesCombined,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  FlaskConical,
  Headphones,
  Inbox,
  Sparkles,
  LayoutDashboard,
  ListTree,
  LoaderCircle,
  Menu,
  Mic,
  Monitor,
  PackageCheck,
  Play,
  Plus,
  RadioTower,
  RotateCcw,
  ShieldAlert,
  SquareActivity,
  Timer,
  Volume2,
  VolumeX,
  Wrench,
  X,
} from "lucide-react";
import {
  Analytics,
  DeckContent,
  Executions,
  Handoff,
  Modal,
  Transcript,
  VoiceHelp,
} from "./Panels";
import {
  ApiError,
  request,
  savedCredentials,
  saveCredentials,
  sessionUrl,
  statusNames,
} from "./session";
import type {
  Credentials,
  ConnectorReport,
  SupervisorDetail,
  VoiceToolSignal,
  Deck,
  Health,
  Mode,
  Page,
  Scenario,
  Session,
} from "./session";
import { VoicePanel } from "./VoicePanel";
import type { Listening, VoiceState } from "./VoicePanel";
import { useReplayNarration } from "./narration";
import { connectVoice } from "./voice";
import type { VoiceConnection } from "./voice";

import { ConnectorBar } from "./Proof";
import {
  IncomingHandoff,
  SupervisorInbox,
  useSupervisorInbox,
} from "./Supervisor";

const initialRef =
  new URLSearchParams(window.location.search)
    .get("escalation")
    ?.slice(0, 150) || "";
const navigation = [
  { key: "console", text: "Voice console", Icon: AudioLines },
  { key: "executions", text: "Execution log", Icon: ListTree },
  { key: "inbox", text: "Supervisor inbox", Icon: Inbox },
  { key: "analytics", text: "Analytics", Icon: ChartNoAxesCombined },
] as const;
const roles: Record<
  Mode,
  { name: string; title: string; subtitle: string; Icon: typeof Headphones }
> = {
  supervisor: {
    name: "Supervisor",
    title: "Voice console",
    subtitle:
      "Oversee frontline conversations, tool activity, and supervisor handoffs.",
    Icon: Headphones,
  },
  technician: {
    name: "Technician",
    title: "Technician hands-free",
    subtitle:
      "Talk through appliance diagnostics and service visits in the field.",
    Icon: Wrench,
  },
  kiosk: {
    name: "Caller / kiosk",
    title: "Storefront kiosk",
    subtitle:
      "Speak with the service desk about an appliance or a technician visit.",
    Icon: Monitor,
  },
};
const reason = (e: unknown) =>
  e instanceof Error ? e.message : "The request could not be completed.";
type Dialog = "voice" | "operator" | "deck" | null;
type Created = Session & { accessToken: string };
function App() {
  const [page, setPage] = useState<Page>(
      initialRef ||
        new URLSearchParams(window.location.search).get("view") === "inbox"
        ? "inbox"
        : "console",
    ),
    [mode, setMode] = useState<Mode>("supervisor"),
    [mobileNav, setMobileNav] = useState(false);
  const [session, setSession] = useState<Session | null>(null),
    [creds, setCreds] = useState<Credentials | null>(null),
    [health, setHealth] = useState<Health | null>(null);
  const activeCreds = useRef<Credentials | null>(null);
  const [connectors, setConnectors] = useState<ConnectorReport | null>(null);
  const [connectorError, setConnectorError] = useState("");
  const [connectorCheck, setConnectorCheck] = useState(0);
  const [voiceNotice, setVoiceNotice] = useState("");
  const [toolSignals, setToolSignals] = useState<VoiceToolSignal[]>([]);
  const [busy, setBusy] = useState(false),
    [joining, setJoining] = useState(true),
    [error, setError] = useState(""),
    [retries, setRetries] = useState(0),
    [reconnecting, setReconnecting] = useState(false);
  const [dialect, setDialect] = useState("AUTO"),
    [noise, setNoise] = useState(true),
    [ambient, setAmbient] = useState(false),
    [listening, setListening] = useState<Listening>("continuous");
  const [voiceState, setVoiceState] = useState<VoiceState>("closed"),
    [level, setLevel] = useState(0),
    [voiceLatency, setVoiceLatency] = useState<number | null>(null);
  const connection = useRef<VoiceConnection | null>(null);
  const voiceRun = useRef(0);
  const [dialog, setDialog] = useState<Dialog>(null),
    [operatorKey, setOperatorKey] = useState(""),
    [deck, setDeck] = useState<Deck | null>(null);
  const [speakerKey, setSpeakerKey] = useState(0);
  const [narrate, setNarrate] = useState(false);
  const narration = useReplayNarration(session, narrate);
  const live = voiceState !== "closed",
    isScenarioRunning =
      session?.status === "active" && Boolean(session.scenario);
  const locked = busy || joining;
  const inbox = useSupervisorInbox(
    creds,
    page === "inbox" ||
      (mode === "supervisor" &&
        (session?.status === "escalated" ||
          Boolean(session?.mode === "live" && session.status === "active"))),
    initialRef,
  );
  const lastLiveReceipt =
    session?.mode === "live"
      ? session.actions.filter((row) => row.status !== "Running").length
      : 0;
  useEffect(() => {
    const controller = new AbortController();
    void request<ConnectorReport>("/api/connectors", {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) {
          setConnectors(data);
          setConnectorError("");
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setConnectors(null);
          setConnectorError(reason(err));
        }
      });
    return () => controller.abort();
  }, [connectorCheck, lastLiveReceipt]);
  const role = roles[mode],
    RoleIcon = role.Icon;
  function applySession(next: Session) {
    if (next.id !== activeCreds.current?.id) return;
    setSession((prev) =>
      prev?.id === next.id &&
      (prev.revision !== undefined && next.revision !== undefined
        ? prev.revision > next.revision
        : Date.parse(prev.updatedAt) > Date.parse(next.updatedAt))
        ? prev
        : next,
    );
  }
  function activate(next: Session, token: string) {
    const access = { id: next.id, token };
    activeCreds.current = access;
    saveCredentials(access);
    setCreds(access);
    setSession(next);
    setVoiceLatency(null);
    setVoiceNotice("");
    setToolSignals([]);
  }
  useEffect(() => {
    const controller = new AbortController();
    async function initialize() {
      setJoining(true);
      setError("");
      try {
        const info = await request<Health>("/api/health", {
          signal: controller.signal,
        });
        setHealth(info);
        const stored = savedCredentials();
        if (stored) {
          try {
            const value = await request<Session>(sessionUrl(stored.id), {
              token: stored.token,
              signal: controller.signal,
            });
            activate(value, stored.token);
            return;
          } catch (e) {
            if (!(e instanceof ApiError) || ![401, 403, 404].includes(e.status))
              throw e;
          }
        }
        const value = await request<Created>("/api/sessions", {
          data: { dialect: "AUTO" },
          signal: controller.signal,
        });
        activate(value, value.accessToken);
      } catch (e) {
        if (!controller.signal.aborted) setError(reason(e));
      } finally {
        if (!controller.signal.aborted) setJoining(false);
      }
    }
    void initialize();
    return () => controller.abort();
  }, [retries]);
  const [tabVisible, setTabVisible] = useState(!document.hidden);
  useEffect(() => {
    const onVisible = () => setTabVisible(!document.hidden);
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);
  const asyncActive =
    live ||
    (tabVisible &&
      !!session &&
      ((session.status === "active" &&
        (Boolean(session.scenario) || session.mode === "live")) ||
        ["escalated", "supervisor"].includes(session.status)));
  useEffect(() => {
    if (!creds || !asyncActive) return;
    const stream = new EventSource(sessionUrl(creds.id, "/events?follow=true"));
    stream.onopen = () => setReconnecting(false);
    stream.onmessage = (event) => {
      try {
        applySession(JSON.parse(event.data) as Session);
      } catch {
        setError("The server sent an unreadable session update.");
      }
    };
    stream.onerror = () => setReconnecting(true);
    return () => {
      stream.close();
      setReconnecting(false);
    };
  }, [creds, asyncActive]);
  useEffect(
    () => () => {
      connection.current?.stop();
    },
    [],
  );
  // The voice transport keeps the caller connected while a handoff is waiting.
  // It closes on the server's explicit taken-over or ended event.

  useEffect(() => {
    if (!mobileNav) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setMobileNav(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mobileNav]);
  function navigate(next: Page) {
    setPage(next);
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "instant" });
  }
  function openPairedInbox() {
    if (!creds) return;
    const url = new URL(window.location.pathname, window.location.origin);
    const ref = session?.escalation?.reference;
    if (ref) url.searchParams.set("escalation", ref);
    else url.searchParams.set("view", "inbox");
    const pane = window.open(
      "about:blank",
      "_blank",
      "popup=yes,width=1080,height=840,resizable=yes,scrollbars=yes",
    );
    if (!pane) {
      setError("Allow this site's popup to open a separate supervisor window.");
      return;
    }
    // Pair only this call's capability. Never place credentials in a link.
    try {
      pane.opener = null;
      if (!saveCredentials(creds, pane.sessionStorage))
        throw new Error("Browser session storage unavailable.");
      pane.location.replace(url.href);
    } catch {
      pane.close();
      setError("The supervisor window could not access this call.");
    }
  }
  function changeMode(next: Mode) {
    if (next !== mode) {
      setMode(next);
      if (!live) setListening("continuous");
      navigate("console");
    }
  }
  function stopVoice() {
    voiceRun.current++;
    connection.current?.stop();
    connection.current = null;
    setVoiceState("closed");
    setLevel(0);
  }
  async function run(work: () => Promise<void>) {
    if (busy || joining) return false;
    setBusy(true);
    setError("");
    try {
      await work();
      return true;
    } catch (e) {
      setError(reason(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function create(liveSession = false, key?: string, judge = false) {
    const fresh = await request<Created>("/api/sessions", {
      data: { dialect, live: liveSession, ...(judge ? { judge: true } : {}) },
      operatorKey: key,
    });
    activate(fresh, fresh.accessToken);
    return fresh;
  }
  async function startJudge() {
    if (!connectors?.judgeLive) return;
    await run(async () => {
      stopVoice();
      await create(true, undefined, true);
      navigate("console");
    });
  }
  async function startDemo(scenario: Scenario) {
    setDialog(null);
    await run(async () => {
      stopVoice();
      const fresh = await create();
      const updated = await request<Session>(sessionUrl(fresh.id, "/demo"), {
        data: { scenario },
        token: fresh.accessToken,
      });
      applySession(updated);
      navigate("console");
    });
  }
  async function newSession() {
    await run(async () => {
      stopVoice();
      await create();
      navigate("console");
    });
  }
  async function send(text: string) {
    if (!creds) return false;
    return run(async () => {
      applySession(
        await request<Session>(sessionUrl(creds.id, "/message"), {
          token: creds.token,
          data: { text },
        }),
      );
    });
  }
  async function takeover() {
    if (!creds) return;
    await run(async () => {
      const ref = session?.escalation?.reference || session?.escalation?.ref;
      if (ref) {
        const result = await request<SupervisorDetail>(
          "/api/supervisor/escalations/" +
            encodeURIComponent(ref) +
            "/takeover",
          { token: creds.token, sessionId: creds.id, data: {} },
        );
        applySession(result.session);
        inbox.select(ref);
        inbox.refresh();
      } else {
        const next = await request<Session>(sessionUrl(creds.id, "/takeover"), {
          token: creds.token,
          data: {},
        });
        applySession(next);
      }
    });
  }
  async function startVoice(key?: string) {
    if (health?.voice !== "configured") {
      setDialog("voice");
      return;
    }
    setDialog(null);
    setOperatorKey("");
    await run(async () => {
      stopVoice();
      const runId = voiceRun.current;
      let fresh: Created;
      try {
        if (
          session?.mode === "live" &&
          creds &&
          ["ready", "active"].includes(session.status)
        ) {
          fresh = { ...session, accessToken: creds.token };
        } else {
          fresh = await create(
            true,
            key,
            Boolean(connectors?.judgeLive && !key),
          );
        }
      } catch (e) {
        if (e instanceof ApiError && [401, 403].includes(e.status)) {
          setDialog("operator");
          if (key) setError("The operator key was rejected.");
          return;
        }
        throw e;
      }
      if (voiceRun.current !== runId) return;
      setVoiceState("connecting");
      try {
        const options = {
          sessionId: fresh.id,
          token: fresh.accessToken,
          dialect,
          noiseFilter: noise,
          onState: (state: VoiceState) => {
            if (voiceRun.current !== runId) return;
            setVoiceState(state);
            if (state === "closed") {
              connection.current = null;
              setLevel(0);
            }
          },
          onLevel: setLevel,
          onLatency: setVoiceLatency,
          onError: setError,
          onNotice: setVoiceNotice,
          onToolEvent: (event: VoiceToolSignal) => {
            if (activeCreds.current?.id !== fresh.id) return;
            setToolSignals((current) =>
              [
                ...current.filter((entry) => entry.callId !== event.callId),
                event,
              ].slice(-24),
            );
            if (event.type === "tool_completed") {
              void request<Session>(sessionUrl(fresh.id), {
                token: fresh.accessToken,
              })
                .then(applySession)
                .catch(() => {
                  if (activeCreds.current?.id === fresh.id)
                    setVoiceNotice(
                      "The live tool update arrived. Waiting for its stored receipt.",
                    );
                });
            }
          },
        };
        const socket = await connectVoice(options);
        if (voiceRun.current !== runId) {
          socket.stop();
          return;
        }
        connection.current = socket;
        socket.setMuted(listening === "push");
        socket.setAmbientNoise(ambient);
      } catch (e) {
        setVoiceState("closed");
        throw e;
      }
    });
  }
  async function toggleNoise() {
    const next = !noise;
    try {
      await connection.current?.setNoiseFilter(next);
      setNoise(next);
    } catch (e) {
      setError(reason(e));
    }
  }
  function toggleAmbient() {
    connection.current?.setAmbientNoise(!ambient);
    setAmbient(!ambient);
  }
  function chooseListening(next: Listening) {
    connection.current?.setMuted(next === "push");
    setListening(next);
  }
  async function showDeck() {
    if (!creds) return;
    await run(async () => {
      const next = await request<Deck>(sessionUrl(creds.id, "/slides"), {
        token: creds.token,
      });
      setDeck(next);
      setSpeakerKey((i) => i + 1);
      setDialog("deck");
    });
  }
  const appStatus = joining
    ? "Connecting"
    : !session
      ? "Offline"
      : reconnecting
        ? "Reconnecting"
        : "Connected";
  const pageName =
    page === "console"
      ? role.title
      : page === "executions"
        ? "Execution log"
        : page === "inbox"
          ? "Supervisor inbox"
          : "Analytics";
  const sessionStatus = session?.status || "ready",
    latency = session?.latencyMs ?? voiceLatency;
  const tag = session?.mode === "live" ? "Live session" : "Sandbox session";
  const metrics = [
    {
      name: "Session state",
      value: session ? statusNames[sessionStatus] : "—",
      Icon: SquareActivity,
      style: "state",
    },
    {
      name: "Tool executions",
      value: String(session?.actions.length ?? 0),
      Icon: PackageCheck,
      style: "tools",
    },
    {
      name: "Voice latency",
      value: latency == null ? "—" : String(Math.round(latency)),
      unit: latency == null ? "" : "ms",
      Icon: Timer,
      style: "latency",
    },
    {
      name: "Barge-ins",
      value: String(session?.interruptions ?? 0),
      Icon: Activity,
      style: "interrupt",
    },
  ];
  return (
    <div className="shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      {mobileNav && (
        <button
          className="nav-scrim"
          aria-label="Close navigation"
          onClick={() => setMobileNav(false)}
        />
      )}
      <aside
        className={"sidebar " + (mobileNav ? "visible" : "")}
        aria-label="Workspace navigation"
      >
        <div className="brand">
          <img src="/vylkor-mark.svg" alt="" width="34" height="34" />
          <span>
            Vylkor <b>Desk</b>
          </span>
          <button
            className="mobile-close icon-btn"
            aria-label="Close navigation"
            onClick={() => setMobileNav(false)}
          >
            <X size={18} />
          </button>
        </div>
        <div className="sidebar-content">
          <div className="nav-label">Workspace</div>
          <nav>
            {navigation.map(({ key, text, Icon }) => (
              <button
                key={key}
                className={page === key ? "active" : ""}
                aria-current={page === key ? "page" : undefined}
                onClick={() => navigate(key)}
              >
                <Icon size={18} />
                {text}
                {page === key && <span className="nav-dot" />}
              </button>
            ))}
          </nav>
          <div className="sidebar-connectors">
            <div className="nav-label">Live providers</div>
            {connectors?.connectors.map((c) => (
              <div
                key={c.id}
                className="sidebar-provider"
                title={c.detail || c.status}
              >
                <i className={c.status} />
                {c.label || c.id}
              </div>
            ))}
            {!connectors && <div>Checking availability</div>}
          </div>
        </div>
        <div className="sidebar-footer">
          <div className="team-mark">GI</div>
          <div>
            <strong>Genz Innovators</strong>
            <span>Team workspace</span>
          </div>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="menu-btn icon-btn"
              aria-label="Open navigation"
              onClick={() => setMobileNav(true)}
            >
              <Menu size={20} />
            </button>
            <LayoutDashboard size={15} />
            <span>Workspace</span>
            <ChevronRight size={13} />
            <strong>{navigation.find((x) => x.key === page)?.text}</strong>
          </div>
          <div className="top-controls">
            <span
              className={
                "connection " + (!session || reconnecting ? "waiting" : "")
              }
            >
              <i />
              {appStatus}
            </span>
            <span className="top-divider" />
            <label className="role-switch">
              <RoleIcon size={15} />
              <select
                aria-label="Workspace mode"
                value={mode}
                onChange={(e) => changeMode(e.target.value as Mode)}
              >
                <option value="supervisor">Supervisor</option>
                <option value="kiosk">Caller / kiosk</option>
                <option value="technician">Technician</option>
              </select>
              <ChevronDown size={13} />
            </label>
          </div>
        </header>
        <main id="main-content">
          <div className="page-heading">
            <div>
              <div className="environment">
                <span className="environment-dot" />
                {tag}
              </div>
              <h1>{pageName}</h1>
              <p>
                {page === "console"
                  ? role.subtitle
                  : page === "executions"
                    ? "Inspect the tool calls and connector payloads for this session."
                    : page === "inbox"
                      ? "Review incoming escalations and take ownership of service calls."
                      : "Review service outcomes and modeled operating costs."}
              </p>
            </div>
            <div className="heading-action">
              <button
                className="neutral-btn"
                disabled={locked || isScenarioRunning}
                onClick={newSession}
              >
                <Plus size={16} />
                New session
              </button>
            </div>
          </div>
          {error && (
            <div className="error-banner" role="alert">
              <CircleAlert size={17} />
              <span>{error}</span>
              {!session && !joining && (
                <button onClick={() => setRetries((i) => i + 1)}>
                  <RotateCcw size={14} /> Retry
                </button>
              )}
              <button aria-label="Dismiss error" onClick={() => setError("")}>
                <X size={15} />
              </button>
            </div>
          )}
          {voiceNotice && (
            <p className="transport-notice" role="status">
              {voiceNotice}
            </p>
          )}
          {mode === "supervisor" &&
            (page === "inbox" ||
              inbox.team ||
              session?.status === "escalated") && (
              <IncomingHandoff inbox={inbox} onOpen={() => navigate("inbox")} />
            )}
          {page === "inbox" && (
            <SupervisorInbox
              inbox={inbox}
              storage={health?.storage || ""}
              onSession={applySession}
            />
          )}
          {page === "console" && (
            <>
              <ConnectorBar
                report={connectors}
                error={connectorError}
                onRefresh={() => setConnectorCheck((i) => i + 1)}
              />
              <section className="judge-launch">
                <span className="judge-icon">
                  <Sparkles size={20} />
                </span>
                <div>
                  <strong>
                    {session?.mode === "live"
                      ? "Live service session"
                      : "Live judge demo"}
                  </strong>
                  <p>
                    {session?.mode === "live"
                      ? "Type a service request below or connect the microphone."
                      : "Try a service request with the dedicated demo calendar, ledger, and receipt destination."}
                  </p>
                </div>
                {session?.mode === "live" &&
                ["ready", "active", "escalated", "supervisor"].includes(
                  session.status,
                ) ? (
                  <div className="paired-judge">
                    <span className="judge-active">Live session open</span>
                    <button className="neutral-btn" onClick={openPairedInbox}>
                      <Inbox size={14} /> Open supervisor window
                    </button>
                  </div>
                ) : (
                  <button
                    className="primary-btn"
                    disabled={
                      locked || isScenarioRunning || !connectors?.judgeLive
                    }
                    onClick={startJudge}
                  >
                    <Play size={14} />
                    {connectors?.judgeLive
                      ? "Start live judge demo"
                      : "Live demo unavailable"}
                  </button>
                )}
              </section>
              <section className="scenario-strip">
                <span className="scenario-emblem">
                  <FlaskConical size={20} />
                </span>
                <div className="scenario-caption">
                  <strong>Sandbox scenarios</strong>
                  <span>Replay a service call with sandbox tools.</span>
                </div>
                <div className="scenario-buttons">
                  <button
                    className="replay-audio"
                    aria-label="Narrate replay with a device voice"
                    aria-pressed={narrate}
                    disabled={!narration.available}
                    title={
                      narration.available
                        ? "Toggle simulated narration using a local browser voice"
                        : "No local browser voice is available"
                    }
                    onClick={() => {
                      if (!narrate) window.speechSynthesis.resume();
                      setNarrate((value) => !value);
                    }}
                  >
                    {narrate ? <Volume2 size={14} /> : <VolumeX size={14} />}
                    <span>
                      {narration.playing
                        ? "Narrating"
                        : narrate
                          ? "Audio on"
                          : "Audio off"}
                    </span>
                  </button>
                  <button
                    className="primary-btn"
                    onClick={() => startDemo("golden")}
                    disabled={locked || isScenarioRunning || !session}
                  >
                    {isScenarioRunning && session?.scenario === "golden" ? (
                      <LoaderCircle className="spin" size={14} />
                    ) : (
                      <Play size={14} fill="currentColor" />
                    )}{" "}
                    Run golden demo
                  </button>
                  <button
                    className="scenario-risk"
                    title="Trigger a ₹6,500 refund and appliance safety escalation"
                    onClick={() => startDemo("escalation")}
                    disabled={locked || isScenarioRunning || !session}
                  >
                    <ShieldAlert size={15} /> Escalation demo
                  </button>
                </div>
              </section>
              <div className="metric-grid">
                {metrics.map(({ name, value, unit, Icon, style }) => (
                  <div className={"metric " + style} key={name}>
                    <div className="metric-head">
                      <span>{name}</span>
                      <Icon size={16} />
                    </div>
                    <div className="metric-value">
                      {style === "state" && (
                        <i className={"state-dot " + sessionStatus} />
                      )}{" "}
                      {value}
                      {unit && <small>{unit}</small>}
                    </div>
                  </div>
                ))}
              </div>
              <div className="dashboard-grid">
                <div className="column">
                  <VoicePanel
                    session={session}
                    dialect={dialect}
                    setDialect={setDialect}
                    live={live}
                    state={voiceState}
                    level={level}
                    busy={
                      locked ||
                      !session ||
                      Boolean(
                        session?.mode === "live" &&
                          ["escalated", "supervisor", "resolved"].includes(
                            session.status,
                          ),
                      )
                    }
                    start={() => startVoice()}
                    stop={stopVoice}
                    noise={noise}
                    toggleNoise={toggleNoise}
                    ambient={ambient}
                    toggleAmbient={toggleAmbient}
                    listening={listening}
                    setListening={chooseListening}
                    hold={(down) => connection.current?.setMuted(!down)}
                    interrupt={() => connection.current?.interrupt()}
                    configured={health?.voice === "configured"}
                  />
                  <Transcript
                    key={session?.id}
                    session={session}
                    send={send}
                    busy={locked}
                  />
                </div>
                <div className="column">
                  <Executions
                    session={session}
                    signals={toolSignals}
                    connectors={connectors}
                    openLog={() => navigate("executions")}
                  />
                  {mode === "supervisor" ? (
                    <Handoff
                      session={session}
                      onTakeover={takeover}
                      onOpen={(ref) => {
                        inbox.select(ref);
                        navigate("inbox");
                      }}
                      busy={locked}
                    />
                  ) : (
                    <section className="panel field-summary">
                      <div className="section-heading">
                        <span className="section-icon">
                          {mode === "technician" ? (
                            <Wrench size={18} />
                          ) : (
                            <Headphones size={18} />
                          )}
                        </span>
                        <h2>
                          {mode === "technician"
                            ? "Field service summary"
                            : "Service summary"}
                        </h2>
                      </div>
                      <p>
                        {session?.summary ||
                          "The service summary will update as this session progresses."}
                      </p>
                    </section>
                  )}
                </div>
              </div>
            </>
          )}
          {page === "executions" && (
            <Executions
              expanded
              session={session}
              connectors={connectors}
              signals={toolSignals}
            />
          )}
          {page === "analytics" && (
            <Analytics session={session} showDeck={showDeck} busy={locked} />
          )}
          <footer className="workspace-footer">
            <span>
              <RadioTower size={13} /> Vylkor Desk
            </span>
            <nav aria-label="Project information">
              <a href="/privacy/">Privacy and data use</a>
              <a href="/terms/">Demo use</a>
            </nav>
            <span>
              {session
                ? "Session " + session.id.slice(0, 8)
                : "Session unavailable"}
              <b>·</b>
              {health?.storage || "Connecting"}
            </span>
          </footer>
        </main>
      </div>
      {dialog === "voice" && (
        <Modal title="Live microphone" onClose={() => setDialog(null)}>
          <VoiceHelp />
          <button
            className="primary-btn"
            onClick={() => startDemo("golden")}
            disabled={locked || isScenarioRunning}
          >
            <Play size={14} /> Run golden demo
          </button>
        </Modal>
      )}
      {dialog === "operator" && (
        <Modal
          title="Start live voice"
          onClose={() => {
            setDialog(null);
            setOperatorKey("");
          }}
        >
          <form
            className="operator-form"
            onSubmit={(e) => {
              e.preventDefault();
              void startVoice(operatorKey);
            }}
          >
            <p>
              This deployment requires an operator key for live Gemini sessions.
            </p>
            <label>
              Operator key
              <input
                type="password"
                autoComplete="off"
                required
                value={operatorKey}
                onChange={(e) => setOperatorKey(e.target.value)}
              />
            </label>
            <button
              className="primary-btn"
              disabled={!operatorKey.trim() || locked}
            >
              <Mic size={15} /> Connect microphone
            </button>
          </form>
        </Modal>
      )}
      {dialog === "deck" && deck && creds && (
        <Modal title="Weekly operations slides" onClose={() => setDialog(null)}>
          <DeckContent
            key={speakerKey}
            deck={deck}
            download={sessionUrl(creds.id, "/slides/export")}
          />
        </Modal>
      )}
    </div>
  );
}
export default App;
