import { useEffect, useRef, useState } from "react";
import {
  BellRing,
  Check,
  Headphones,
  Inbox,
  PhoneCall,
  RefreshCw,
  Send,
  Volume2,
  VolumeX,
} from "lucide-react";
import {
  ApiError,
  clockTime,
  errorMessage,
  readEvents,
  request,
} from "./session";
import type { HandoffItem, Receipt, SupervisorDetail } from "./session";
import { ProofLink, ReceiptProof, zendeskTicketLink } from "./Proof";
import { PhoneActivity } from "./PhoneActivity";

type Connector = { id: string; label: string; status: string; detail: string };

type TicketPage = { tickets: Receipt[]; nextCursor: string | null };

function ZendeskTickets({ cases }: { cases: HandoffItem[] }) {
  const [tickets, setTickets] = useState<Receipt[]>([]);
  const [cursor, setCursor] = useState("");
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const ctl = new AbortController();
    const query = new URLSearchParams(cursor ? { after: cursor } : undefined);
    void request<TicketPage>("/api/supervisor/zendesk-tickets?" + query, { signal: ctl.signal })
      .then((page) => {
        if (ctl.signal.aborted) return;
        setTickets((previous) => cursor ? [...previous, ...page.tickets] : page.tickets);
        setNext(page.nextCursor);
        setError("");
      })
      .catch((err) => {
        if (ctl.signal.aborted) return;
        if (err instanceof ApiError && [401, 403].includes(err.status)) setTickets([]);
        setError(errorMessage(err));
      });
    return () => ctl.abort();
  }, [cursor, retry]);

  const links = new Map<string, string>();
  for (const receipt of [...cases.flatMap((item) => item.dispatches ?? []), ...tickets]) {
    const link = zendeskTicketLink(receipt);
    if (link) links.set(link.href, link.label);
  }
  return (
    <>
      {links.size > 0 && <section aria-label="Linked Zendesk tickets">
        <h3>Linked Zendesk tickets</h3>
        <div className="ticket-links">{Array.from(links, ([url, label]) => (
          <ProofLink key={url} url={url} label={label} />
        ))}</div>
      </section>}
      {error && <p className="error-text" role="alert">{error} <button className="text-btn"
        onClick={() => { setError(""); setRetry(value => value + 1); }}>Retry ticket links</button></p>}
      {next && <button className="text-btn" onClick={() => { setCursor(next); setNext(null); }}>Show more tickets</button>}
    </>
  );
}

const detailPath = (ref: string) =>
  "/api/supervisor/escalations/" + encodeURIComponent(ref);
export default function Supervisor({ initialRef, technician = false, onWaiting }: {
  initialRef: string; technician?: boolean; onWaiting?: (item: HandoffItem | null) => void;
}) {
  const [rows, setRows] = useState<HandoffItem[]>([]),
    [selected, setSelected] = useState(initialRef),
    [detail, setDetail] = useState<SupervisorDetail | null>(null);
  const [sync, setSync] = useState("Connecting…"),
    [error, setError] = useState(""),
    [detailError, setDetailError] = useState(""),
    [cycle, setCycle] = useState(0),
    [busy, setBusy] = useState(false),
    [reply, setReply] = useState("");
  const [sound, setSound] = useState(false),
    audio = useRef<AudioContext | null>(null),
    announced = useRef(new Set<string>());
  const wanted = useRef(selected);
  const draft = useRef({target: "", text: "", id: ""});
  const [visible, setVisible] = useState(!document.hidden);
  useEffect(() => {
    const change = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", change);
    return () => document.removeEventListener("visibilitychange", change);
  }, []);
  useEffect(() => {
    if (!visible) return;
    const ctl = new AbortController();
    let timer = 0;
    function update(data: { items: HandoffItem[] }) {
      if (!ctl.signal.aborted) {
        setRows(technician ? data.items.filter(item => item.reason === "TECHNICAL_SPECIALIST") : data.items);
        setSync("Receiving updates");
        setError("");
      }
    }
    async function listen() {
      try {
        update(await request("/api/supervisor/inbox", { signal: ctl.signal }));
        await readEvents("/api/supervisor/inbox/events", ctl.signal, update);
      } catch (e) {
        if (ctl.signal.aborted) return;
        if (e instanceof ApiError && [401, 403].includes(e.status)) {
          setRows([]);
          setSync("Access unavailable");
          setError(e.message);
          return;
        }
        setError(errorMessage(e));
      }
      if (!ctl.signal.aborted) {
        setSync("Reconnecting…");
        timer = window.setTimeout(listen, 2500);
      }
    }
    void listen();
    return () => {
      ctl.abort();
      window.clearTimeout(timer);
    };
  }, [cycle, visible, technician]);
  const [connectorsOpen, setConnectorsOpen] = useState(false);
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [connectorError, setConnectorError] = useState(false);
  useEffect(() => {
    if (!visible || technician) return;
    const ctl = new AbortController();
    async function readConnectors() {
      try {
        const data = await request<{ connectors: Connector[] }>("/api/connectors", { signal: ctl.signal });
        if (!ctl.signal.aborted) { setConnectors(data.connectors); setConnectorError(false); }
      } catch {
        if (!ctl.signal.aborted) { setConnectors([]); setConnectorError(true); }
      }
    }
    void readConnectors();
    const timer = window.setInterval(readConnectors, 65000);
    return () => { ctl.abort(); window.clearInterval(timer); };
  }, [cycle, visible, technician]);
  const zendesk = connectors.find(c => c.id === "zendesk");
  const zendeskLive = zendesk?.status === "verified";
  const ticketMode = zendeskLive ? "ZENDESK LIVE" : zendesk?.status === "fallback" ? "FIRESTORE NATIVE" : "";
  useEffect(() => {
    wanted.current = selected;
    setDetail(previous => previous?.item.ref === selected ? previous : null);
    setDetailError("");
    if (!selected || !visible) return;
    const ctl = new AbortController();
    let retry = 0;
    const update = (next: SupervisorDetail) => {
      if (ctl.signal.aborted) return false;
      if (technician && next.item.reason !== "TECHNICAL_SPECIALIST") {
        setDetail(null); setDetailError("This case belongs to a different queue."); return false;
      }
      setDetail(next); setDetailError("");
      return next.item.status !== "resolved";
    };
    async function listen() {
      try {
        const first = await request<SupervisorDetail>(detailPath(selected), { signal: ctl.signal });
        if (!update(first)) return;
        await readEvents<SupervisorDetail>(detailPath(selected) + "/events", ctl.signal, update);
      } catch (err) {
        if (ctl.signal.aborted) return;
        setDetailError(errorMessage(err));
        if (err instanceof ApiError && [401, 403, 404].includes(err.status)) {
          setDetail(null); return;
        }
      }
      if (!ctl.signal.aborted) retry = window.setTimeout(listen, 2500);
    }
    void listen();
    return () => { ctl.abort(); window.clearTimeout(retry); };
  }, [selected, visible, cycle, technician]);
  useEffect(() => { setReply(""); }, [selected]);
  const incoming = rows.find((r) => r.ref === selected && r.status === "waiting")
    ?? rows.find((r) => r.status === "waiting");
  useEffect(() => { onWaiting?.(incoming || null); }, [incoming, onWaiting]);
  useEffect(() => {
    let mounted = true;
    const arm = () => {
      try {
        audio.current ??= new AudioContext();
        void audio.current.resume().then(() => {
          if (mounted && audio.current?.state === "running") setSound(true);
        }).catch(() => {});
      } catch { /* The visual alert works without Web Audio. */ }
      window.removeEventListener("pointerdown", arm); window.removeEventListener("keydown", arm);
    };
    if (navigator.userActivation?.isActive) arm();
    else {
      window.addEventListener("pointerdown", arm, { passive: true });
      window.addEventListener("keydown", arm);
    }
    return () => {
      mounted = false;
      window.removeEventListener("pointerdown", arm); window.removeEventListener("keydown", arm);
    };
  }, []);
  useEffect(() => {
    const ctx = audio.current;
    if (
      !sound ||
      !incoming ||
      !ctx ||
      ctx.state !== "running" ||
      announced.current.has(incoming.ref)
    )
      return;
    announced.current.add(incoming.ref);
    [640, 835].forEach((hz, index) => {
      const osc = ctx.createOscillator(),
        amp = ctx.createGain(),
        t = ctx.currentTime + index * 0.17;
      osc.frequency.value = hz;
      amp.gain.setValueAtTime(0.0001, t);
      amp.gain.exponentialRampToValueAtTime(0.05, t + 0.015);
      amp.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
      osc.connect(amp).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.17);
      osc.onended = () => {
        osc.disconnect();
        amp.disconnect();
      };
    });
  }, [incoming, sound]);
  useEffect(
    () => () => {
      void audio.current?.close().catch(() => {});
    },
    [],
  );
  async function toggleSound() {
    if (sound) {
      setSound(false);
      return;
    }
    try {
      audio.current ??= new AudioContext();
      await audio.current.resume();
      setSound(true);
    } catch (e) {
      setError(errorMessage(e));
    }
  }
  async function change(action: "message" | "takeover" | "resolve") {
    if (!selected || busy) return;
    const target = selected;
    setBusy(true);
    setDetailError("");
    try {
      if (action === "message" && (draft.current.target !== target || draft.current.text !== reply)) {
        draft.current = {target, text: reply, id: crypto.randomUUID()};
      }
      const next = await request<SupervisorDetail>(
        detailPath(target) + "/" + action,
        { data: action === "message" ? { text: reply, requestId: draft.current.id } : {} },
      );
      if (wanted.current === target) {
        setDetail(next);
        setReply(""); draft.current = {target: "", text: "", id: ""};
      }
      setRows((old) => old.map((r) => (r.ref === target ? next.item : r)));
    } catch (e) {
      if (wanted.current === target) setDetailError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <div className="page-intro intro-actions">
        <div>
          {technician ? <h2>Technical specialist queue</h2> : <h1>Supervisor inbox</h1>}
          <p>Review escalations and email customers about their cases.</p>
        </div>
        <div className="button-line">
          <button className="neutral-btn" onClick={toggleSound}>
            {sound ? <Volume2 size={15} /> : <VolumeX size={15} />}Alerts{" "}
            {sound ? "on" : "off"}
          </button>
          <button
            className="icon-btn"
            aria-label="Refresh inbox"
            onClick={() => setCycle((v) => v + 1)}
          >
            <RefreshCw size={16} />
          </button>
        </div>
      </div>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {!technician && <><details className="card connector-details" onToggle={(event) => setConnectorsOpen(event.currentTarget.open)}>
        <summary>Service connectors {ticketMode && <span className="status-pill">{ticketMode}</span>}</summary>
        {connectorError && <p className="muted">Connector status unavailable.</p>}
        {connectors.map(c => <p key={c.id}><strong>{c.label}</strong> · {c.status}<br/><small>{c.detail}</small></p>)}
        {connectorsOpen && visible && zendeskLive && <ZendeskTickets cases={rows} />}
      </details>
      <PhoneActivity visible={visible} /></>}
      {incoming && (
        <div className="handoff-note" role="status">
          <BellRing size={20} />
          <div>
            <strong>New case for review</strong>
            {incoming.priority === "urgent" && <span className="priority-badge">HIGH PRIORITY · URGENT</span>}
            <p>
              {incoming.route} · {incoming.ref}
            </p>
          </div>
          <button
            className="neutral-btn"
            onClick={() => setSelected(incoming.ref)}
          >
            Review
          </button>
        </div>
      )}
      <div className="inbox-grid">
        <section className="card inbox-list">
          <h2>
            <Inbox size={19} />
            Handoff queue
          </h2>
          <small className="muted">{sync}</small>
          {rows.length ? (
            <ul>
              {rows.map((r) => (
                <li key={r.ref}>
                  <button
                    aria-pressed={r.ref === selected}
                    onClick={() => setSelected(r.ref)}
                  >
                    <strong>{r.route || "Service desk"}</strong>
                    {r.priority === "urgent" && <span className="priority-badge">HIGH PRIORITY · URGENT</span>}
                    <small>
                      {r.ref} · {r.status}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-note">No escalations in this queue.</p>
          )}
        </section>
        <section className="card case-detail">
          <h2>
            <Headphones size={19} />
            Case details
          </h2>
          {detailError && (
            <p className="error-text" role="alert">
              {detailError}
            </p>
          )}
          {!detail ? (
            <p className="empty-note">
              {selected && !detailError
                ? "Loading case…"
                : "Select a case to see its conversation and routing receipts."}
            </p>
          ) : (
            <>
              <div className="case-title">
                <strong>{detail.item.route || "Service desk"}</strong>
                {detail.item.priority === "urgent" && <span className="priority-badge">HIGH PRIORITY · URGENT</span>}
                <span className="status-pill">{detail.item.status}</span>
              </div>
              <p>{detail.item.ref}</p>
              <p>{detail.item.summary}</p>
              {detail.item.callbackPhone && /^\+[1-9]\d{7,14}$/.test(detail.item.callbackPhone) && (
                <a className="neutral-btn" href={"tel:" + detail.item.callbackPhone}>
                  <PhoneCall size={16} /> Call back by phone
                </a>
              )}
              {detail.item.risks?.map((risk, i) => (
                <p key={i} className="note">
                  {risk.detail}
                </p>
              ))}
              {detail.item.dispatches?.map((r, i) => (
                <div key={i} className="dispatch">
                  <strong>
                    {r.name || r.provider} · {r.status}
                  </strong>
                  <ReceiptProof receipt={r} />
                </div>
              ))}
              <div className="case-transcript">
                {detail.session.transcript?.map((line, i) => (
                  <div
                    className={"utterance " + line.speaker}
                    key={line.id || i}
                  >
                    <div>
                      <strong>{line.speaker}</strong>
                      <time>{clockTime(line.time)}</time>
                    </div>
                    <p>{line.text}</p>
                  </div>
                ))}
              </div>
              {detail.updates?.length > 0 && <section aria-label="Customer email updates">
                <h3>Customer updates</h3>
                {detail.updates.map((update, i) => <div key={i} className="dispatch">
                  <strong>{update.team} · {update.status}</strong><p>{update.message}</p>
                  <small>{clockTime(update.createdAt)} · {update.emailStatus === "accepted" ? "Emailed" : "Email pending"}</small>
                </div>)}
              </section>}
              {detail.canEmail === false && <p>This caller needs a verified customer email before you can send an update.</p>}
              {detail.item.status === "waiting" && (
                <button
                  className="primary-btn"
                  disabled={busy || detail.canEmail === false}
                  onClick={() => change("takeover")}
                >
                  <Headphones size={16} />
                  Accept case
                </button>
              )}
              {["taken", "accepted"].includes(detail.item.status) && (
                <>
                  <form
                    className="message-entry"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (reply.trim()) void change("message");
                    }}
                  >
                    <input
                      aria-label="Customer email message"
                      placeholder="Write an email update for the customer…"
                      required
                      maxLength={1800}
                      value={reply}
                      onChange={(e) => setReply(e.target.value)}
                    />
                    <button
                      className="send-btn"
                      aria-label="Email customer"
                      disabled={busy || !reply.trim() || detail.canEmail === false}
                    >
                      <Send size={16} />
                    </button>
                  </form>
                  <button
                    className="neutral-btn"
                    disabled={busy}
                    onClick={() => change("resolve")}
                  >
                    <Check size={15} />
                    Resolve case
                  </button>
                </>
              )}
            </>
          )}
        </section>
      </div>
    </>
  );
}
