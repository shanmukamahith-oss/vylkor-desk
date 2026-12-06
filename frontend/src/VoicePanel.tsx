import { useEffect, useState } from "react";
import {
  AudioLines,
  ChevronDown,
  Fingerprint,
  Hand,
  Headphones,
  Mic,
  MicOff,
  Radio,
  Settings2,
  Square,
  Waves,
} from "lucide-react";
import type { Session } from "./session";
import { Signal } from "./Signal";
export type VoiceState =
  | "connecting"
  | "listening"
  | "speaking"
  | "interrupted"
  | "standby"
  | "closed";
export type Listening = "continuous" | "push";
const dialects = [
  "AUTO",
  "HINGLISH",
  "TANGLISH",
  "HINDI",
  "TAMIL",
  "TELUGU",
  "KANNADA",
  "MALAYALAM",
  "BENGALI",
  "MARATHI",
  "GUJARATI",
  "PUNJABI",
  "ODIA",
  "ASSAMESE",
  "ENGLISH",
];
function duration(session: Session | null, now: number) {
  if (!session || session.status === "ready") return "00:00";
  const start = new Date(session.createdAt).getTime(),
    end = ["active", "escalated"].includes(session.status)
      ? now
      : new Date(session.updatedAt).getTime();
  const seconds = Math.max(0, Math.round((end - start) / 1000)) || 0;
  return (
    String(Math.floor(seconds / 60)).padStart(2, "0") +
    ":" +
    String(seconds % 60).padStart(2, "0")
  );
}
type Props = {
  session: Session | null;
  dialect: string;
  setDialect: (s: string) => void;
  live: boolean;
  state: VoiceState;
  level: number;
  busy: boolean;
  start: () => void;
  stop: () => void;
  noise: boolean;
  toggleNoise: () => void;
  ambient: boolean;
  toggleAmbient: () => void;
  listening: Listening;
  setListening: (l: Listening) => void;
  hold: (down: boolean) => void;
  interrupt: () => void;
  configured: boolean;
};
export function VoicePanel(p: Props) {
  const { session, live } = p;
  const [now, setNow] = useState(Date.now);
  const [settings, setSettings] = useState(false);
  const [pressed, setPressed] = useState(false);
  useEffect(() => {
    if (!session || !["active", "escalated"].includes(session.status)) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [session]);
  const simulated = Boolean(session?.scenario && session.status === "active");
  const caption =
    live && (p.state === "standby" || session?.status === "escalated")
      ? "Waiting for supervisor · still listening"
      : live
        ? p.state === "speaking"
          ? "Agent speaking"
          : p.state === "interrupted"
            ? "Playback interrupted"
            : p.state === "connecting"
              ? "Connecting microphone"
              : "Microphone connected"
        : simulated
          ? "Simulated voice session"
          : session?.status === "completed"
            ? "Session complete"
            : session?.status === "escalated"
              ? "Handoff requested"
              : session?.status === "supervisor"
                ? "Supervisor in control"
                : "Voice engine standby";
  const signalLabel = live
    ? "MIC INPUT"
    : simulated
      ? "SIMULATED SIGNAL"
      : "SIGNAL PREVIEW";
  const effectiveDialect = simulated || live ? session?.dialect : p.dialect;
  const activeDialect = String(effectiveDialect || "AUTO").toUpperCase();
  function setHold(value: boolean) {
    setPressed(value);
    p.hold(value);
  }
  return (
    <section className="voice-panel" aria-label="Voice session">
      <div className="voice-heading">
        <div className="voice-brand">
          <span className="voice-emblem">
            <AudioLines size={23} />
          </span>
          <div>
            <div className="voice-word">VYLKOR VOICE</div>
            <h2>Voice session</h2>
          </div>
        </div>
        <span className="voice-badge">
          <span className={"light " + (simulated || live ? "bright" : "")} />
          {live ? "LIVE" : simulated ? "REPLAY" : "STANDBY"}
        </span>
      </div>
      <div className="signal-stage">
        <div className="signal-meta">
          <span>
            <i /> {signalLabel}
          </span>
          <time>{duration(session, now)}</time>
        </div>
        <Signal level={p.level} live={live} simulation={simulated} />
        <div className="ruler" aria-hidden="true" />
      </div>
      <div className="voice-status">
        <div>
          <span className="voice-status-dot" />
          <strong>{caption}</strong>
        </div>
        <label className="dialect">
          <span className="sr-only">Voice dialect</span>
          <select
            aria-label="Voice dialect"
            disabled={live || simulated}
            value={dialects.includes(activeDialect) ? activeDialect : "AUTO"}
            onChange={(e) => p.setDialect(e.target.value)}
          >
            {dialects.map((d) => (
              <option key={d} value={d}>
                {d === "AUTO" ? "AUTO DIALECT" : d}
              </option>
            ))}
          </select>
          <ChevronDown size={11} />
        </label>
      </div>
      <div className="voice-controls">
        {!live ? (
          <button
            className="mic-btn"
            disabled={p.busy || simulated}
            onClick={p.start}
          >
            <Mic size={16} /> Start live voice
          </button>
        ) : (
          <>
            <button className="mic-btn" onClick={p.stop}>
              <Square size={13} /> End voice
            </button>
            {p.listening === "push" ? (
              <button
                className={"hold-btn " + (pressed ? "pressed" : "")}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  setHold(true);
                }}
                onPointerUp={() => setHold(false)}
                onPointerCancel={() => setHold(false)}
                onKeyDown={(e) => {
                  if (e.key === " " || e.key === "Enter") {
                    e.preventDefault();
                    setHold(true);
                  }
                }}
                onKeyUp={(e) => {
                  if (e.key === " " || e.key === "Enter") {
                    e.preventDefault();
                    setHold(false);
                  }
                }}
                onBlur={() => setHold(false)}
              >
                <Mic size={14} /> Hold to talk
              </button>
            ) : (
              <button className="hold-btn" onClick={p.interrupt}>
                <Hand size={14} /> Interrupt
              </button>
            )}
          </>
        )}
        <button
          className={"voice-settings " + (settings ? "open" : "")}
          aria-label="Audio settings"
          aria-expanded={settings}
          title="Audio settings"
          onClick={() => setSettings((v) => !v)}
        >
          <Settings2 size={17} />
        </button>
        <button
          className="noise-filter"
          aria-pressed={p.noise}
          onClick={p.toggleNoise}
        >
          <Waves size={15} />{" "}
          <span>
            Noise filter <strong>{p.noise ? "on" : "off"}</strong>
          </span>
        </button>
      </div>
      {!!session?.actions.length && (
        <div className="mcp-pills" aria-label="Invoked connectors">
          <span>MCP</span>
          {[
            ["HOME", /home|sensor|reset/i],
            [
              "WORKSPACE",
              /calendar|workspace|drive|sheets|gmail|slides|warranty|dispatch|ledger|receipt|sop/i,
            ],
            ["ZENDESK", /zendesk|ticket/i],
          ].flatMap(([label, matcher]) =>
            (matcher as RegExp).test(
              session.actions
                .map((action) => action.provider + " " + action.tool)
                .join(" "),
            )
              ? [<b key={String(label)}>{String(label)}</b>]
              : [],
          )}
        </div>
      )}
      {settings && (
        <div className="audio-settings">
          <label>
            <Headphones size={15} />
            <span>Microphone mode</span>
            <select
              value={p.listening}
              onChange={(e) => p.setListening(e.target.value as Listening)}
            >
              <option value="continuous">Hands-free</option>
              <option value="push">Push to talk</option>
            </select>
          </label>
          <label>
            <Radio size={15} />
            <span>Simulate street noise</span>
            <input
              type="checkbox"
              checked={p.ambient}
              onChange={p.toggleAmbient}
            />
          </label>
          <p>
            {p.configured ? <Fingerprint size={13} /> : <MicOff size={13} />}{" "}
            {p.configured
              ? "Gemini Live available"
              : "Live voice requires Gemini credentials."}
          </p>
        </div>
      )}
    </section>
  );
}
