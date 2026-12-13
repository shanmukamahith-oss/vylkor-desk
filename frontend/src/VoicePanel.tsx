import { useEffect, useImperativeHandle, useRef, useState } from "react";
import type { Ref } from "react";
import {
  AudioLines,
  ChevronDown,
  CircleHelp,
  CalendarClock,
  MapPin,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  ShieldCheck,
  Timer,
} from "lucide-react";
import { CallMenu, HandoffCard } from "./CallMenu";
import { Signal } from "./Signal";
import "./acoustics.css";
import { Actions, Transcript } from "./Panels";
import { connectVoice, unlockCallAudio } from "./voice";
import type { CallInput, VoiceConnection, VoiceState } from "./voice";
import {
  ApiError,
  errorMessage,
  readEvents,
  request,
  sessionUrl,
} from "./session";
import type { Access, Profile, Session, PhoneChannels } from "./session";

type Created = Session & { accessToken: string };
import Hotline from "./Hotline";

export type VoicePanelControls = {
  start: (deviceId?: string) => void; answer: (id: string, audio?: ReturnType<typeof unlockCallAudio>) => void; stop: () => void;
};
const states: Record<VoiceState, string> = {
  closed: "Ready to call",
  connecting: "Connecting…",
  listening: "Connected · Listening",
  speaking: "Vylkor is speaking",
  interrupted: "Listening",
};
function duration(ms: number | null | undefined) {
  if (ms == null || !Number.isFinite(ms)) return "—";
  return ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(2) + " s";
}
function terminal(status?: string) {
  return status === "completed" || status === "resolved";
}
function restore(uid: string): Access | null {
  try {
    const data = JSON.parse(
      sessionStorage.getItem("vylkor.call." + uid) || "null",
    );
    return typeof data?.id === "string" && typeof data?.token === "string"
      ? data
      : null;
  } catch {
    return null;
  }
}
function VoiceDiagnosticLog() {
  const [events, setEvents] = useState<string[]>([]);
  useEffect(() => {
    const record = (event: Event) => {
      const detail = (event as CustomEvent<Record<string, unknown>>).detail;
      setEvents(prev => [...prev.slice(-255), JSON.stringify(detail)]);
    };
    window.addEventListener("vylkor:voice-diagnostic", record);
    return () => window.removeEventListener("vylkor:voice-diagnostic", record);
  }, []);
  return <details><summary>Voice connection events</summary>
    <pre aria-label="Voice connection events" style={{overflow: "auto", maxHeight: 240}}>{events.join("\n")}</pre>
  </details>;
}

export function VoicePanel({
  ref,
  uid,
  profile,
  supervisor = false,
  hotline,
  onProfile,
  onSchedule,
}: {
  ref: Ref<VoicePanelControls>;
  uid: string;
  profile: Profile;
  supervisor?: boolean;
  hotline: PhoneChannels;
  onSchedule: () => void;
  onProfile: () => void;
}) {
  const [access, setAccess] = useState<Access | null>(() => restore(uid));
  const endedCall = useRef<string | null>(null);
  const credentials = useRef<Access | null>(access),
    current = useRef<Session | null>(null),
    creating = useRef<Promise<Access> | null>(null);
  const mounted = useRef(true),
    generation = useRef(0);
  const [session, setSession] = useState<Session | null>(null),
    [voice, setVoice] = useState<VoiceState>("closed"),
    [level, setLevel] = useState(0),
    [muted, setMuted] = useState(false);
  const mediaAbort = useRef<AbortController | null>(null);
  const connection = useRef<VoiceConnection | null>(null),
    starting = useRef(false),
    sending = useRef(false);
  const [working, setWorking] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [streamError, setStreamError] = useState("");
  const [modelMs, setModelMs] = useState<number | null>(null),
    [toolMs, setToolMs] = useState<number | null>(null),
    [dialect, setDialect] = useState("AUTO");
  const [menuOpen, setMenuOpen] = useState(false);
  const pendingInput = useRef<CallInput | null>(null);
  const [help, setHelp] = useState(false);
  const [firstAudio, setFirstAudio] = useState<number | null>(null);
  const [cutoff, setCutoff] = useState<number | null>(null);
  const [floor, setFloor] = useState<number | null>(null);
  const [captureSettings, setCaptureSettings] = useState<MediaTrackSettings | null>(null);
  const [stressNoise, setStressNoise] = useState(false);
  const accept = (next: Session) => {
    if (!mounted.current || credentials.current?.id !== next.id) return;
    if (
      current.current?.id === next.id &&
      (next.revision ?? 0) < (current.current.revision ?? 0)
    )
      return;
    current.current = next;
    setSession(next);
  };
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      mediaAbort.current?.abort();
      connection.current?.stop();
    };
  }, []);
  useEffect(() => {
    if (!access) return;
    const ctl = new AbortController();
    let retry = 0;
    function stop() {
      ctl.abort();
      window.clearTimeout(retry);
    }
    async function connect() {
      if (!access) return;
      try {
        const state = await request<Session>(sessionUrl(access.id), {
          token: access.token,
          signal: ctl.signal,
        });
        if (ctl.signal.aborted) return;
        setStreamError("");
        accept(state);
        if (terminal(state.status)) return;
        await readEvents<Session>(
          sessionUrl(access.id, "/events"),
          ctl.signal,
          (next) => {
            if (ctl.signal.aborted) return false;
            accept(next);
            setStreamError("");
            return !terminal(next.status);
          },
          access.token,
        );
        if (!ctl.signal.aborted && !terminal(current.current?.status)) {
          setStreamError("Reconnecting conversation updates…");
          retry = window.setTimeout(connect, 1500);
        }
      } catch (e) {
        if (ctl.signal.aborted) return;
        if (
          typeof e === "object" &&
          e !== null &&
          "status" in e &&
          [403, 404].includes(Number(e.status))
        ) {
          credentials.current = null;
          current.current = null;
          setSession(null);
          setAccess(null);
          try {
            sessionStorage.removeItem("vylkor.call." + uid);
          } catch {
            /* Tab storage may be disabled. */
          }
          return;
        }
        setStreamError(errorMessage(e));
        retry = window.setTimeout(connect, 4000);
      }
    }
    void connect();
    return stop;
  }, [access, uid]);
  async function getCall(callbackId?: string, signal?: AbortSignal, deviceId?: string): Promise<Access> {
    if (creating.current) return creating.current;
    if (!callbackId && !deviceId && credentials.current && !current.current) {
      const c = credentials.current;
      try {
        accept(await request<Session>(sessionUrl(c.id), { token: c.token }));
      } catch (error) {
        if (!(error instanceof ApiError && [403, 404].includes(error.status)))
          throw error;
      }
    }
    if (
      !callbackId && !deviceId &&
      credentials.current &&
      current.current &&
      current.current.id !== endedCall.current &&
      !current.current.customerCallEnded &&
      !terminal(current.current.status)
    )
      return credentials.current;
    const endpoint = callbackId ? "/api/callbacks/" + encodeURIComponent(callbackId) + "/answer" : "/api/sessions";
    creating.current = request<Created>(endpoint, {
      data: callbackId ? {} : { dialect, ...(deviceId ? {deviceId} : {}) }, signal,
    }).then((next) => {
      if (!mounted.current || signal?.aborted) throw new Error("The call panel has closed.");
      const c = { id: next.id, token: next.accessToken };
      credentials.current = c;
      setAccess(c);
      accept(next);
      try {
        sessionStorage.setItem("vylkor.call." + uid, JSON.stringify(c));
      } catch {
        /* Tab storage may be disabled. */
      }
      setNotice("");
      setModelMs(null);
      setToolMs(null);
      return c;
    });
    try {
      return await creating.current;
    } finally {
      creating.current = null;
    }
  }
  async function startCall(callbackId?: string, readyAudio?: ReturnType<typeof unlockCallAudio>, deviceId?: string) {
    if (starting.current || connection.current || sending.current) {
      if (readyAudio) void readyAudio.context.close().catch(() => {});
      if (callbackId || deviceId) setError("Finish the current interaction before joining another call.");
      return;
    }
    starting.current = true;
    const run = ++generation.current;
    const ctl = new AbortController();
    mediaAbort.current = ctl;
    const cancelBackgroundStart = () => {
      if (document.visibilityState !== "visible") stopCall();
    };
    if (readyAudio) document.addEventListener("visibilitychange", cancelBackgroundStart);
    const still = () => mounted.current && generation.current === run;
    setError("");
    setNotice("");
    setMuted(false);
    setVoice("connecting");
    setMenuOpen(!callbackId);
    pendingInput.current = null;
    setFirstAudio(null);
    setCutoff(null);
    setFloor(null);
    setCaptureSettings(null);
    let unlocked: ReturnType<typeof unlockCallAudio> | undefined;
    try {
      unlocked = readyAudio ?? unlockCallAudio(); // The browser gesture is still active here, before any network request.
      await unlocked.resumed;
      if (!still()) { await unlocked.context.close(); return; }
      const c = await getCall(callbackId, ctl.signal, deviceId);
      if (!still()) {
        await unlocked.context.close();
        return;
      }
      const conn = await connectVoice(
        {
          sessionId: c.id,
          token: c.token,
          dialect,
          signal: ctl.signal,
          stressNoise: supervisor && stressNoise,
          onCallerTurn: () => { if (still()) setMenuOpen(false); },
          onAcoustics: (dbfs) => { if (still()) setFloor(dbfs); },
          onFirstAudio: (ms) => { if (still()) setFirstAudio(ms); },
          onCutoff: (ms) => { if (still()) setCutoff(ms); },
          onCaptureSettings: (settings) => { if (still()) setCaptureSettings(settings); },
          onState: (s) => {
            if (still()) {
              setVoice(s);
              if (s === "closed") {
                connection.current = null;
                setMuted(false);
                setLevel(0);
              }
            }
          },
          onLevel: (l) => {
            if (still()) setLevel(l);
          },
          onModelLatency: (ms) => {
            if (still()) setModelMs(ms);
          },
          onToolLatency: (ms) => {
            if (still()) setToolMs(ms);
          },
          onError: (msg) => {
            if (still()) setError(msg);
          },
          onNotice: (msg) => {
            if (still()) setNotice(msg);
          },
          onToolEvent: (event) => {
            if (!still()) return;
            if (event.type === "tool_started") {
              setNotice("Working on " + event.name.replaceAll("_", " ") + "…");
            } else {
              setNotice("");
              void request<Session>(sessionUrl(c.id), { token: c.token })
                .then(accept)
                .catch(() => {});
            }
          },
        },
        unlocked,
      );
      if (!still()) {
        conn.stop();
        return;
      }
      connection.current = conn;
      if (pendingInput.current) {
        conn.select(pendingInput.current);
        pendingInput.current = null;
      }
    } catch (e) {
      if (unlocked && unlocked.context.state !== "closed")
        void unlocked.context.close().catch(() => {});
      if (still()) {
        setError(errorMessage(e));
        setVoice("closed");
      }
    } finally {
      document.removeEventListener("visibilitychange", cancelBackgroundStart);
      starting.current = false;
    }
  }
  useImperativeHandle(ref, () => ({
    start: deviceId => void startCall(undefined, undefined, deviceId),
    answer: (id, audio) => void startCall(id, audio),
    stop: stopCall,
  }));
  function choose(input: CallInput) {
    setMenuOpen(input.type === "menu_select" && input.option === "7");
    if (connection.current?.select(input)) return;
    if (starting.current) pendingInput.current = input;
  }
  function stopCall() {
    endedCall.current = credentials.current?.id ?? null;
    pendingInput.current = null;
    ++generation.current;
    mediaAbort.current?.abort();
    connection.current?.stop();
    connection.current = null;
    setMuted(false);
    setVoice("closed");
    setLevel(0);
    setNotice("Call ended.");
  }
  async function send(message: string) {
    if (connection.current) {
      setMenuOpen(false);
      return connection.current.select({type: "customer_text", text: message});
    }
    if (sending.current || starting.current) return false;
    sending.current = true;
    setWorking(true);
    setError("");
    try {
      const c = await getCall();
      const next = await request<Session>(sessionUrl(c.id, "/message"), {
        token: c.token,
        data: { text: message },
      });
      accept(next);
      return true;
    } catch (e) {
      if (mounted.current) setError(errorMessage(e));
      return false;
    } finally {
      sending.current = false;
      if (mounted.current) setWorking(false);
    }
  }
  const live = voice !== "closed" && voice !== "connecting",
    active = voice !== "closed";
  const latest = session?.escalation;
  return (
    <>
      <div className="page-intro">
        <h1>Service desk</h1>
        <p>Describe your appliance issue or ask about an existing repair.</p>
      </div>
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      <div className="desk-grid">
        <section className="call-card">
          <div className="call-head">
            <span className="call-mark">
              <AudioLines size={23} />
            </span>
            <button
              className="help-btn"
              aria-expanded={help}
              aria-label="Call help"
              onClick={() => setHelp((v) => !v)}
            >
              <CircleHelp size={19} />
            </button>
          </div>
          <h2>Talk to Vylkor</h2>
          <p>Start a hands-free call with your appliance service assistant.</p>
          {help && (
            <div className="call-help">
              Allow microphone access when prompted. You can interrupt the
              assistant by speaking, or send a written message below.
            </div>
          )}
          <div
            className={"call-state" + (live ? " connected" : "")}
            role="status"
          >
            <i />
            {states[voice]}
          </div>
          <Signal level={level} live={live && !muted} />
          <div className="call-controls">
            {active ? (
              <>
                <button
                  className="light-btn"
                  disabled={!live}
                  onClick={() => {
                    connection.current?.setMuted(!muted);
                    setMuted(!muted);
                  }}
                >
                  {muted ? <MicOff size={16} /> : <Mic size={16} />}{" "}
                  {muted ? "Unmute" : "Mute"}
                </button>
                <button className="finish-btn" onClick={stopCall}>
                  <PhoneOff size={16} />
                  {voice === "connecting" ? "Cancel" : "End call"}
                </button>
              </>
            ) : (
              <button
                className="light-btn"
                onClick={() => void startCall()}
              >
                <Phone size={16} />
                Start call
              </button>
            )}
            <label className="dialect">
              <span className="sr-only">Call language</span>
              <select
                aria-label="Call language"
                value={dialect}
                onChange={(e) => setDialect(e.target.value)}
                disabled={active}
              >
                <option value="AUTO">Auto language</option>
                <option value="ENGLISH">English</option>
                <option value="TELUGU">Telugu</option>
                <option value="KANNADA">Kannada</option>
                <option value="HINDI">Hindi</option>
                <option value="TAMIL">Tamil</option>
                <option value="MALAYALAM">Malayalam</option>
                <option value="MARATHI">Marathi</option>
                <option value="BENGALI">Bengali</option>
              </select>
              <ChevronDown size={14} />
            </label>
          </div>
          {active && <CallMenu open={menuOpen} setOpen={setMenuOpen} onSelect={choose} />}
        </section>
        <aside className="aside-cards">
          <Hotline channels={hotline} card onBrowserCall={() => void startCall()} />
          <section className="card ops-card schedule-quick"><h2><CalendarClock size={19}/> Schedule a call</h2>
            <p>Choose when Vylkor rings in your portal. We’ll email a join link and Calendar invite.</p>
            <button className="text-btn" onClick={onSchedule}>Choose a callback time</button></section>
          <section className="card address-card">
            <MapPin size={20} />
            <h2>Service address</h2>
            <p>
              {profile.address.line1}, {profile.address.street}
              <br />
              {profile.address.city}, {profile.address.state}{" "}
              {profile.address.pincode}
            </p>
            <button className="text-btn" onClick={onProfile}>
              Update profile
            </button>
          </section>
          <section className="card timing">
            <Timer size={19} />
            <h2>Response timing</h2>
            <dl>
              <div>
                <dt>ASR to Gemini audio</dt>
                <dd>{duration(firstAudio)}</dd>
              </div>
              <div>
                <dt>Model first byte</dt>
                <dd>{duration(modelMs ?? session?.modelFirstByteMs)}</dd>
              </div>
              <div>
                <dt>MCP / Workspace + Zendesk</dt>
                <dd>{duration(toolMs ?? session?.workspaceToolMs)}</dd>
              </div>
            </dl>
          </section>
          <section className="card acoustics" aria-label="Acoustic resilience">
            <AudioLines size={19} />
            <h2>Acoustic resilience</h2>
            <dl>
              <div><dt>Ambient noise floor</dt><dd>{floor === null ? "—" : floor + " dBFS"}</dd></div>
              <div><dt>Gemini interrupt to silence</dt><dd>{duration(cutoff)}</dd></div>
            </dl>
            <ul aria-label="Microphone processing">
              {([["AEC", "echoCancellation"], ["NS", "noiseSuppression"], ["AGC", "autoGainControl"]] as const).map(([label, key]) => {
                const value = captureSettings?.[key];
                return <li key={key} data-active={value === true}>
                  {label} {value === true ? "on" : value === false ? "off" : "unreported"}
                </li>;
              })}
            </ul>
            {new URLSearchParams(location.search).get("voiceDiagnostics") === "1" && <VoiceDiagnosticLog />}
            {supervisor && <details>
              <summary>Supervisor diagnostics</summary>
              <label>
                <input type="checkbox" checked={stressNoise} disabled={voice === "connecting"}
                  onChange={e => {
                    setStressNoise(e.target.checked);
                    connection.current?.setStressNoise(e.target.checked);
                  }}/>
                Street / workshop noise mix
              </label>
              <p>Adds generated noise to the microphone stream for this call.</p>
            </details>}
          </section>
        </aside>
      </div>
      {streamError && (
        <div role="status" className="note">
          {streamError}
        </div>
      )}
      {notice && (
        <div role="status" className="note">
          {notice}
        </div>
      )}
      <HandoffCard session={session} active={active} onSelect={choose} />
      {latest && !session?.priorityContact?.reference && (
        <div className="handoff-note">
          <ShieldCheck size={20} />
          <div>
            <strong>
              {session?.status === "supervisor"
                ? "Supervisor reviewing by email"
                : "Supervisor handoff"}
            </strong>
            <p>
              {[latest.route, latest.reference || latest.ref]
                .filter(Boolean)
                .join(" · ")}
            </p>
          </div>
        </div>
      )}
      <Transcript session={session} busy={working} onSend={send} />
      <Actions session={session} />
    </>
  );
}
