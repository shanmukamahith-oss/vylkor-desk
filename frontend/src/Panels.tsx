import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Activity, ChevronDown, MessageSquare, Send } from "lucide-react";
import { ActionProof } from "./Proof";
import { clockTime } from "./session";
import type { Session } from "./session";

export function Transcript({
  session,
  busy,
  onSend,
}: {
  session: Session | null;
  busy: boolean;
  onSend: (message: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const lines = session?.transcript || [];
  useEffect(() => {
    if (stick.current && list.current)
      list.current.scrollTop = list.current.scrollHeight;
  }, [lines.length, session?.id]);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const msg = draft.trim();
    if (!msg || busy) return;
    if (await onSend(msg)) setDraft("");
  }
  const roles = {
    caller: "You",
    agent: "Vylkor Desk",
    system: "Service desk",
    supervisor: "Supervisor",
  };
  return (
    <section className="card conversation">
      <h2>
        <MessageSquare size={20} />
        Conversation
      </h2>
      <div
        className="transcript"
        role="log"
        aria-label="Call transcript"
        aria-live="polite"
        aria-relevant="additions text"
        ref={list}
        onScroll={() => {
          const el = list.current;
          if (el)
            stick.current =
              el.scrollHeight - el.clientHeight - el.scrollTop < 32;
        }}
      >
        {lines.length ? (
          lines.map((line, i) => (
            <div key={line.id || i} className={"utterance " + line.speaker}>
              <div>
                <strong>{roles[line.speaker] || "Service desk"}</strong>
                <time>{clockTime(line.time)}</time>
              </div>
              <p>{line.text}</p>
            </div>
          ))
        ) : (
          <p className="empty-note">
            Speak on a call or send a message to start troubleshooting.
          </p>
        )}
      </div>
      <form className="message-entry" onSubmit={submit}>
        <label className="sr-only" htmlFor="customer-message">
          Message the service desk
        </label>
        <input
          id="customer-message"
          placeholder="Message the service desk…"
          maxLength={1800}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
        />
        <button
          className="send-btn"
          aria-label="Send message"
          disabled={busy || !draft.trim()}
        >
          <Send size={17} />
        </button>
      </form>
    </section>
  );
}
export function Actions({ session }: { session: Session | null }) {
  const items = session?.actions || [];
  if (!items.length) return null;
  return (
    <section className="card action-list">
      <h2>
        <Activity size={20} />
        Service activity
      </h2>
      {items.map((a) => (
        <details key={a.id}>
          <summary>
            <strong>{a.label || a.tool.replaceAll("_", " ")}</strong>
            <span>{a.status}</span>
            <ChevronDown size={15} />
          </summary>
          <ActionProof action={a} />
        </details>
      ))}
    </section>
  );
}
