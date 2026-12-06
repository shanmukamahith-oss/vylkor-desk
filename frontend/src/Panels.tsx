import { ActionProof, ReceiptProof } from "./Proof";
import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  Activity,
  ArrowDownToLine,
  ArrowRight,
  AudioLines,
  BadgeIndianRupee,
  BookOpen,
  Braces,
  CalendarDays,
  ChartNoAxesCombined,
  Check,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleDot,
  CircleHelp,
  Clock3,
  FileChartColumnIncreasing,
  FileStack,
  Headphones,
  House,
  Layers3,
  ListChecks,
  MessageSquare,
  Mic,
  MonitorCog,
  PlugZap,
  Presentation,
  Send,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Ticket,
  UserRound,
  UserRoundCheck,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { Deck, Session, ToolAction } from "./session";
import { clockTime } from "./session";

export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    return () => el?.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="modal"
      aria-label={title}
      onCancel={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-content">
        <div className="modal-title">
          <h2>{title}</h2>
          <button
            className="icon-btn"
            aria-label="Close dialog"
            onClick={onClose}
          >
            <X size={19} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

export function SectionTitle({
  icon: Icon,
  title,
  trailing,
  caption,
}: {
  icon: LucideIcon;
  title: string;
  trailing?: ReactNode;
  caption?: string;
}) {
  return (
    <div className="section-head">
      <div className="section-heading">
        <span className="section-icon">
          <Icon size={18} strokeWidth={1.8} />
        </span>
        <div>
          <h2>{title}</h2>
          {caption && <p>{caption}</p>}
        </div>
      </div>
      {trailing}
    </div>
  );
}
function providerType(action: ToolAction) {
  const text = (action.provider + " " + action.tool).toLowerCase();
  if (action.mode === "live")
    return {
      Icon: Layers3,
      name: action.payload?.result?.provider || action.provider || action.tool,
      color: "green",
    };
  if (/zendesk|ticket/.test(text))
    return { Icon: Ticket, name: "Zendesk", color: "orange" };
  if (/home|sensor|reset/.test(text))
    return { Icon: House, name: "Google Home", color: "blue" };
  if (/calendar|dispatch|slot/.test(text))
    return { Icon: CalendarDays, name: "Google Calendar", color: "purple" };
  if (/gmail|email/.test(text))
    return { Icon: Send, name: "Gmail", color: "pink" };
  if (/slide|deck/.test(text))
    return { Icon: Presentation, name: "Google Slides", color: "orange" };
  if (/sheet|ledger/.test(text))
    return { Icon: ListChecks, name: "Google Sheets", color: "green" };
  if (/drive|doc|warranty|sop/.test(text))
    return { Icon: BookOpen, name: "Drive / Docs", color: "blue" };
  return {
    Icon: Layers3,
    name: action.provider || "Workspace",
    color: "purple",
  };
}
const connectors = [
  {
    name: "Google Home",
    text: "Appliance diagnostics & reset",
    Icon: House,
    color: "blue",
  },
  {
    name: "Zendesk",
    text: "Tickets & escalation notes",
    Icon: Ticket,
    color: "orange",
  },
  {
    name: "Google Workspace",
    text: "Dispatch, service records & receipts",
    Icon: Layers3,
    color: "purple",
  },
];
function ConnectorRows() {
  return (
    <div className="connector-list">
      {connectors.map(({ name, text, Icon, color }) => (
        <div className="connector-row" key={name}>
          <span className={"provider " + color}>
            <Icon size={17} />
          </span>
          <div>
            <strong>{name}</strong>
            <small>{text}</small>
          </div>
          <PlugZap
            className="connector-plug"
            size={15}
            aria-label="Available connector"
          />
        </div>
      ))}
    </div>
  );
}
export function Executions({
  session,
  expanded = false,
  openLog,
  connectors,
  signals = [],
}: {
  session: Session | null;
  expanded?: boolean;
  openLog?: () => void;
  connectors?: import("./session").ConnectorReport | null;
  signals?: import("./session").VoiceToolSignal[];
}) {
  const rows = session?.actions || [];
  const pendingSignals = signals.filter(
    (signal) =>
      !rows.some(
        (row) =>
          row.callId === signal.callId &&
          (signal.type === "tool_started" || row.status !== "Running"),
      ),
  );
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <section className={"panel executions " + (expanded ? "expanded" : "")}>
      <SectionTitle
        icon={Terminal}
        title={expanded ? "Tool executions" : "MCP execution"}
        trailing={
          <span className="count-label">
            {rows.length} {rows.length === 1 ? "action" : "actions"}
          </span>
        }
      />
      {!!pendingSignals.length && (
        <div className="tool-signals" aria-live="polite">
          {pendingSignals.map((signal) => (
            <div key={signal.callId}>
              <span className="tiny-pulse" />
              <strong>{signal.name.replace(/_/g, " ")}</strong>
              <span>
                {signal.type === "tool_started"
                  ? "Running"
                  : (signal.status || "Finished") +
                    " · awaiting stored receipt"}
              </span>
              {signal.externalId && <code>{signal.externalId}</code>}
            </div>
          ))}
        </div>
      )}
      {!rows.length ? (
        <>
          {!pendingSignals.length && (
            <div className="empty-log">
              <span className="tiny-pulse" />
              <span>Waiting for the first tool call</span>
            </div>
          )}
          {session?.mode === "live" ? (
            <>
              <div className="subheading">Live connector availability</div>
              <div className="live-empty-providers">
                {connectors?.connectors.map((c) => (
                  <span key={c.id} className={"provider-health " + c.status}>
                    <i />
                    {c.label} ·{" "}
                    {c.status === "verified" ? "verified live" : c.status}
                  </span>
                ))}
              </div>
            </>
          ) : (
            <>
              <div className="subheading">Sandbox connectors</div>
              <ConnectorRows />
            </>
          )}
        </>
      ) : (
        <div className={"execution-list " + (expanded ? "unbounded" : "")}>
          <div className="table-labels">
            <span>Tool / action</span>
            <span>Status</span>
          </div>
          {[...rows].reverse().map((action) => {
            const { Icon, name, color } = providerType(action);
            const isOpen = selected === action.id;
            const status = String(action.status);
            const badge = /running|pending/i.test(status)
              ? "working"
              : action.success === false ||
                  /fail|denied|error|blocked|review|partial|unavailable/i.test(
                    status,
                  )
                ? "danger"
                : "done";
            return (
              <div className="execution-item" key={action.id}>
                <button
                  className="execution-row"
                  aria-expanded={isOpen}
                  onClick={() => setSelected(isOpen ? null : action.id)}
                >
                  <span className={"provider " + color}>
                    <Icon size={16} />
                  </span>
                  <span className="execution-detail">
                    <strong>{name}</strong>
                    <small>{action.label || action.tool}</small>
                  </span>
                  <span className={"result " + badge}>
                    {badge === "done" ? (
                      <Check size={11} />
                    ) : (
                      <CircleDot size={10} />
                    )}{" "}
                    {status}
                  </span>
                  <ChevronDown size={13} className={isOpen ? "rotate" : ""} />
                </button>
                {action.mode === "live" && !isOpen && (
                  <div className="inline-proof">
                    <span className="audit-times">
                      Started {clockTime(action.startedAt || action.time)}
                      {action.status !== "Running" &&
                        (action.finishedAt || action.timestamp) &&
                        " · Finished " +
                          clockTime((action.finishedAt || action.timestamp)!)}
                    </span>
                    <ReceiptProof
                      receipt={{
                        externalId: action.externalId,
                        proofUrl: action.proofUrl,
                        data: action.data,
                      }}
                    />
                  </div>
                )}
                {isOpen && (
                  <div className="payload">
                    <div>
                      <Braces size={13} /> {action.mode} payload ·{" "}
                      {clockTime(action.time)}
                    </div>
                    <ActionProof action={action} />
                    <pre>{JSON.stringify(action.payload, null, 2)}</pre>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {!expanded && (
        <button className="panel-link" onClick={openLog}>
          View execution log <ArrowRight size={14} />
        </button>
      )}
    </section>
  );
}

const speakers = {
  agent: { name: "Vylkor", Icon: AudioLines },
  caller: { name: "Caller", Icon: UserRound },
  supervisor: { name: "Supervisor", Icon: Headphones },
  system: { name: "System", Icon: MonitorCog },
};
export function Transcript({
  session,
  send,
  busy,
}: {
  session: Session | null;
  send: (text: string) => Promise<boolean>;
  busy: boolean;
}) {
  const [message, setMessage] = useState("");
  const [follow, setFollow] = useState(true);
  const list = useRef<HTMLDivElement>(null);
  const lines = session?.transcript || [];
  useEffect(() => {
    if (follow && list.current)
      list.current.scrollTop = list.current.scrollHeight;
  }, [lines.length, follow]);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const text = message.trim();
    if (text && (await send(text))) setMessage("");
  }
  const closed =
    session?.status === "completed" || session?.status === "resolved";
  return (
    <section className="panel transcript">
      <SectionTitle
        icon={MessageSquare}
        title="Session transcript"
        trailing={
          <span className="count-label">
            {lines.length} {lines.length === 1 ? "entry" : "entries"}
          </span>
        }
      />
      {lines.length ? (
        <div
          className="transcript-feed"
          ref={list}
          onScroll={() => {
            const el = list.current;
            if (el)
              setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 32);
          }}
        >
          {lines.map((line) => {
            const who = speakers[line.speaker] || speakers.system;
            return (
              <div className={"line " + line.speaker} key={line.id}>
                <span className="speaker-icon">
                  <who.Icon size={14} />
                </span>
                <div>
                  <div className="line-by">
                    <strong>{who.name}</strong>
                    <time>{clockTime(line.time)}</time>
                  </div>
                  <p>{line.text}</p>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="transcript-empty">
          <span className="empty-quote">
            <MessageSquare size={21} />
          </span>
          <div>
            <strong>The conversation starts here</strong>
            <p>
              {session?.mode === "live"
                ? "Try “Book an AC technician tomorrow at 10 AM.”"
                : "Run a scenario or send a caller message."}
            </p>
          </div>
        </div>
      )}
      <form className="compose" onSubmit={submit}>
        <input
          aria-label="Caller message"
          placeholder={closed ? "Session complete" : "Type a caller message…"}
          maxLength={1500}
          value={message}
          disabled={!session || busy || closed}
          onChange={(e) => setMessage(e.target.value)}
        />
        <button
          type="submit"
          aria-label="Send caller message"
          disabled={!message.trim() || busy || !session || closed}
        >
          <Send size={16} />
        </button>
      </form>
    </section>
  );
}
export function Handoff({
  session,
  onTakeover,
  onOpen,
  busy,
}: {
  session: Session | null;
  onTakeover: () => void;
  onOpen: (ref: string) => void;
  busy: boolean;
}) {
  const risks = session?.risks || [],
    taken = session?.status === "supervisor";
  return (
    <section className={"panel handoff " + (risks.length ? "at-risk" : "")}>
      <SectionTitle
        icon={risks.length ? ShieldAlert : ShieldCheck}
        title="Warm handoff"
        trailing={
          <span className={"protect " + (risks.length ? "warn" : "")}>
            <i />
            {taken ? "Taken over" : risks.length ? "Flagged" : "Monitoring"}
          </span>
        }
      />
      {risks.length ? (
        <div className="risk-list">
          {risks.map((risk, i) => (
            <div key={risk.kind + String(i)}>
              <ShieldAlert size={15} />
              <span>
                <strong>{risk.kind.replace(/_/g, " ")}</strong>
                {risk.detail}
              </span>
            </div>
          ))}
        </div>
      ) : (
        <p className="guard-copy">
          Safety hazards, sustained anger, and claims above{" "}
          <strong>₹5,000</strong> trigger a supervisor handoff.
        </p>
      )}
      {session?.summary && <p className="handoff-summary">{session.summary}</p>}
      {session?.escalation && (
        <div className="case-handoff-stamp">
          <strong>{session.escalation.reference}</strong>{" "}
          {session.escalation.route}
          {session.escalation.confirmation && (
            <p>{session.escalation.confirmation}</p>
          )}
          {session.escalation.dispatches?.map((r, i) => (
            <ReceiptProof key={i} receipt={r} />
          ))}
        </div>
      )}
      <button
        className="neutral-btn handoff-btn"
        disabled={
          !session || busy || !["active", "escalated"].includes(session.status)
        }
        onClick={onTakeover}
      >
        <UserRoundCheck size={15} />
        {taken ? "Supervisor in control" : "Take over call"}
        <ArrowRight size={14} />
      </button>
      {session?.escalation?.reference && (
        <button
          className="neutral-btn handoff-btn"
          onClick={() => onOpen(session.escalation?.reference || "")}
        >
          {taken ? "Reply as supervisor" : "Review handoff"}
          <ChevronRight size={14} />
        </button>
      )}
    </section>
  );
}
function Stat({
  icon: Icon,
  name,
  value,
  hint,
}: {
  icon: LucideIcon;
  name: string;
  value: string;
  hint: string;
}) {
  return (
    <div className="analytic-stat">
      <Icon size={18} />
      <span>{name}</span>
      <strong>{value}</strong>
      <small>{hint}</small>
    </div>
  );
}
export function Analytics({
  session,
  showDeck,
  busy,
}: {
  session: Session | null;
  showDeck: () => void;
  busy: boolean;
}) {
  const m = session?.metrics;
  return (
    <div className="analytics">
      <section className="panel">
        <SectionTitle icon={ChartNoAxesCombined} title="Session analytics" />
        <div className="analytic-stats">
          <Stat
            icon={Mic}
            name="Sessions"
            value={String(m?.calls ?? 0)}
            hint="Recorded session count"
          />
          <Stat
            icon={CircleCheck}
            name="Completed"
            value={String(m?.completed ?? 0)}
            hint="Completed sessions"
          />
          <Stat
            icon={Activity}
            name="First-contact fix"
            value={
              m?.firstContactFixPct == null
                ? "—"
                : Math.round(m.firstContactFixPct) + "%"
            }
            hint="Resolved without dispatch"
          />
          <Stat
            icon={Clock3}
            name="Average latency"
            value={
              m?.avgLatencyMs == null ? "—" : Math.round(m.avgLatencyMs) + " ms"
            }
            hint="Measured voice turns"
          />
        </div>
      </section>
      <div className="analytics-pair">
        <section className="panel">
          <SectionTitle icon={BadgeIndianRupee} title="Cost per call" />
          <p className="cost-note">Illustrative operating model</p>
          <div className="model-row">
            <span>AI voice agent</span>
            <strong>₹15</strong>
            <i style={{ width: "16%" }} />
          </div>
          <div className="model-row human">
            <span>Human agent</span>
            <strong>₹95</strong>
            <i />
          </div>
          <div className="model-total">
            <strong>84%</strong>
            <span>modeled savings per call</span>
          </div>
        </section>
        <section className="panel ops-deck">
          <SectionTitle
            icon={FileChartColumnIncreasing}
            title="Weekly operations slides"
          />
          <div className="deck-art" aria-hidden="true">
            <FileStack size={46} strokeWidth={1.2} />
            <span />
            <i />
          </div>
          <p>Preview the session summary and export a portable slide deck.</p>
          <button
            className="neutral-btn"
            disabled={!session || busy}
            onClick={showDeck}
          >
            <Presentation size={15} /> Preview slides <ChevronRight size={14} />
          </button>
        </section>
      </div>
    </div>
  );
}
export function DeckContent({
  deck,
  download,
}: {
  deck: Deck;
  download: string;
}) {
  const [index, setIndex] = useState(0);
  const slide = deck.slides[index];
  return (
    <>
      <p className="modal-intro">{deck.title}</p>
      {slide ? (
        <div className="slide-preview">
          <div className="slide-overline">
            <Presentation size={14} /> Vylkor Desk
          </div>
          <h3>{slide.title}</h3>
          <ul>
            {slide.bullets.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </div>
      ) : (
        <p>No slides available for this session.</p>
      )}
      <div className="deck-footer">
        <div className="slide-nav">
          <button
            className="icon-btn"
            disabled={index === 0}
            aria-label="Previous slide"
            onClick={() => setIndex((i) => i - 1)}
          >
            <ChevronRight className="back" size={16} />
          </button>
          <span>
            {slide ? index + 1 : 0} / {deck.slides.length}
          </span>
          <button
            className="icon-btn"
            disabled={index >= deck.slides.length - 1}
            aria-label="Next slide"
            onClick={() => setIndex((i) => i + 1)}
          >
            <ChevronRight size={16} />
          </button>
        </div>
        <a
          className="primary-btn"
          href={download}
          download
          referrerPolicy="no-referrer"
        >
          <ArrowDownToLine size={15} /> Export HTML
        </a>
      </div>
    </>
  );
}
export function VoiceHelp() {
  return (
    <>
      <div className="help-note">
        <CircleHelp size={22} />
        <p>
          Gemini Live is unavailable on this server. The golden and escalation
          scenarios work with the sandbox connectors.
        </p>
      </div>
      <p className="modal-intro">
        Configure Gemini in the backend to enable microphone streaming and
        measured speech latency.
      </p>
    </>
  );
}
