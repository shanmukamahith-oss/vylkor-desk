import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { BellRing, CalendarClock, Clock3, PhoneIncoming, Volume2 } from "lucide-react";
import { ProofLink } from "./Proof";
import { unlockCallAudio } from "./voice";
import { categories } from "./Identity";
import { errorMessage, request, visitTime } from "./session";
import { istInput, istSlot, languages } from "./operations";
import type { Callback } from "./operations";

function SlotField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return <label>Preferred date and time (IST)
    <input type="datetime-local" required min={istInput(new Date(Date.now() + 60000))} max={istInput(new Date(Date.now() + 29 * 86400000))}
      value={value} onChange={e => onChange(e.target.value)} /></label>;
}

export function ScheduleCall({ email, phone, onSaved, onAlerts, alertsEnabled }: {
  email: string; phone: string; onSaved: () => void; onAlerts: () => void; alertsEnabled: boolean;
}) {
  const [slot, setSlot] = useState("");
  const [appliance, setAppliance] = useState("");
  const [issue, setIssue] = useState("");
  const [language, setLanguage] = useState("English");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const attempt = useRef({ key: "", id: "" });
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(""); setConfirmation("");
    if (!issue.trim() || !appliance) { setError("Choose an appliance and enter the issue."); return; }
    const body = { slot: istSlot(slot), appliance, issue: issue.trim(), language };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: crypto.randomUUID() };
    setBusy(true);
    try {
      await request("/api/callbacks", { data: { ...body, requestId: attempt.current.id } });
      setConfirmation("Callback scheduled for " + visitTime(body.slot) + ". Your portal will ring and we’ll email a join link and Calendar invite.");
      attempt.current = { key: "", id: "" };
      setSlot(""); setIssue(""); onSaved();
    } catch (err) { setError(errorMessage(err)); }
    finally { setBusy(false); }
  }
  return <>
    <div className="page-intro"><h1>Schedule a call</h1><p>Choose when Vylkor Desk should ring inside your portal about your appliance.</p></div>
    <div className="ops-columns"><form className="card ops-card ops-form" onSubmit={submit}>
      <h2><CalendarClock size={20}/> Callback details</h2>
      <SlotField value={slot} onChange={setSlot}/>
      <div className="ops-field-row"><label>Appliance<select aria-label="Appliance" value={appliance} required onChange={e => setAppliance(e.target.value)}>
        <option value="">Choose an appliance</option>{categories.map(({ name }) => <option key={name}>{name}</option>)}
        <option>Other appliance</option></select></label>
      <label>Preferred language<select aria-label="Preferred language" value={language} onChange={e => setLanguage(e.target.value)}>
        {languages.map(l => <option key={l}>{l}</option>)}</select></label></div>
      <label>Issue summary<textarea required minLength={2} maxLength={600} rows={3} value={issue} onChange={e => setIssue(e.target.value)}
        placeholder="What would you like help with?"/></label>
      <div className="ops-field-row"><label>Confirmation email<input type="email" readOnly value={email}/></label>
        <label>Registered phone<input type="tel" readOnly value={phone}/></label></div>
      {error && <p className="error-text" role="alert">{error}</p>}
      {confirmation && <p className="success-note" role="status">{confirmation}</p>}
      <button className="primary-btn" disabled={busy}><CalendarClock size={16}/>{busy ? "Scheduling…" : "Schedule callback"}</button>
    </form><aside className="card ops-card"><h2><BellRing size={20}/> When it’s time</h2>
      <p>Keep the portal open to hear it ring. At the scheduled time, we’ll also email you a one-tap join link and a Calendar invite.</p>
      <button className="neutral-btn" onClick={onAlerts} disabled={alertsEnabled}><Volume2 size={16}/>
        {alertsEnabled ? "Sound alerts enabled" : "Enable sound & browser alerts"}</button>
    </aside></div>
  </>;
}

export function CallbackList({ items, error, onReschedule, onAnswer, onRing }: {
  items?: Callback[]; error?: string; onReschedule?: (item: Callback) => void;
  onAnswer?: (item: Callback) => void; onRing?: (item: Callback) => Promise<void>;
}) {
  const [working, setWorking] = useState("");
  const [actionError, setActionError] = useState("");
  async function ring(item: Callback) {
    if (working || !onRing) return;
    setWorking(item.id); setActionError("");
    try { await onRing(item); } catch (e) { setActionError(errorMessage(e)); }
    finally { setWorking(""); }
  }
  return <section className="card ops-card"><h2><Clock3 size={19}/> Scheduled callbacks</h2>
    {error && <p role="status">{error}</p>}{actionError && <p role="alert" className="error-text">{actionError}</p>}
    {!items ? !error && <p>Loading callbacks…</p> : !items.length ? <p>No callbacks scheduled.</p> :
      <ul className="ops-list">{items.map(c => <li key={c.id}><div className="ops-item-heading">
        <strong>{c.appliance}</strong><span className="status-pill">{c.status}</span></div>
        <p>{visitTime(c.slot)} · {c.language}</p><p>{c.issue}</p><div className="button-line">
          <ProofLink url={c.calendarUrl} label="Open calendar event"/>
          {onAnswer && c.status === "ringing" && <button className="primary-btn" onClick={() => onAnswer(c)}>Answer call</button>}
          {onAnswer && c.status === "answered" && c.answerChannel === "web" &&
            <button className="neutral-btn" onClick={() => onAnswer(c)}>Resume callback</button>}
          {onReschedule && ["scheduled", "ringing"].includes(c.status) &&
            <button className="text-btn" onClick={() => onReschedule(c)}>Reschedule</button>}
          {onRing && c.status === "scheduled" && <button className="neutral-btn" disabled={!!working}
            onClick={() => void ring(c)}><BellRing size={15}/>{working === c.id ? "Requesting ring…" : "Test Ring Now"}</button>}
        </div></li>)}</ul>}
  </section>;
}

export function CallbackDialog({ item, reschedule, autoAnswer, onClose, onAnswer, onSaved }: {
  item: Callback; reschedule: boolean; autoAnswer: boolean; onClose: () => void;
  onAnswer: (audio?: ReturnType<typeof unlockCallAudio>) => void; onSaved: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [editing, setEditing] = useState(reschedule);
  const [slot, setSlot] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [audioHint, setAudioHint] = useState("");
  const answerAction = useRef(onAnswer);
  const claimed = useRef(false);
  useEffect(() => { answerAction.current = onAnswer; }, [onAnswer]);
  useEffect(() => {
    if (!autoAnswer || editing || item.status !== "ringing") return;
    let disposed = false;
    let checking = false;
    let context: AudioContext | undefined;
    let timer = 0;
    const visible = () => document.visibilityState === "visible" && document.hasFocus() &&
      !("prerendering" in document && document.prerendering === true);
    const closeAudio = () => {
      if (context && context.state !== "closed") void context.close().catch(() => {});
      context = undefined;
    };
    async function check() {
      if (checking || disposed || claimed.current || !visible()) return;
      checking = true;
      try {
        const permission = await navigator.permissions?.query({ name: "microphone" as PermissionName });
        if (disposed || claimed.current || !visible()) return;
        if (permission?.state !== "granted") {
          setAudioHint(permission?.state === "denied" ? "Allow microphone access in your browser, then choose Answer."
            : "Choose Answer to enable your microphone and connect.");
          return;
        }
        const unlocked = unlockCallAudio();
        context = unlocked.context;
        await Promise.race([unlocked.resumed, new Promise<void>(resolve => { timer = window.setTimeout(resolve, 650); })]);
        if (disposed || claimed.current || !visible()) return;
        if (context.state !== "running") { setAudioHint("Choose Answer to enable call audio in this browser."); return; }
        claimed.current = true;
        context = undefined; // The customer voice panel now owns the running context.
        answerAction.current(unlocked);
      } catch {
        if (!disposed && !claimed.current) setAudioHint("Choose Answer to enable call audio in this browser.");
      } finally {
        window.clearTimeout(timer); closeAudio();
        if (!disposed && !visible()) checking = false;
      }
    }
    const wake = () => { void check(); };
    wake();
    window.addEventListener("focus", wake);
    document.addEventListener("visibilitychange", wake);
    document.addEventListener("prerenderingchange", wake);
    return () => {
      disposed = true; window.clearTimeout(timer); closeAudio();
      window.removeEventListener("focus", wake);
      document.removeEventListener("visibilitychange", wake);
      document.removeEventListener("prerenderingchange", wake);
    };
  }, [autoAnswer, editing, item.status]);
  function answerNow() {
    if (claimed.current) return;
    claimed.current = true;
    onAnswer();
  }
  useEffect(() => { const el = dialog.current; el?.showModal(); el?.querySelector("h2")?.focus(); return () => el?.close(); }, []);
  async function submit(e: FormEvent) {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError("");
    try {
      await request("/api/callbacks/" + encodeURIComponent(item.id) + "/reschedule", { data: { slot: istSlot(slot) } });
      onSaved(); onClose();
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  }
  return <dialog className="ops-dialog" ref={dialog} aria-labelledby="callback-dialog-heading" onCancel={e => { e.preventDefault(); onClose(); }}>
    <span className="ops-icon"><PhoneIncoming size={26}/></span>
    <h2 id="callback-dialog-heading" tabIndex={-1}>{editing ? "Reschedule your callback" : "Incoming Scheduled Call from Vylkor Desk"}</h2>
    <p>{item.appliance} · {item.language}</p><p>{item.issue}</p><small>{visitTime(item.slot)}</small>
    {audioHint && !editing && <p role="status">{audioHint}</p>}
    {editing ? <form className="ops-form" onSubmit={submit}><SlotField value={slot} onChange={setSlot}/>
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="button-line"><button className="primary-btn" disabled={busy}>{busy ? "Saving…" : "Save new time"}</button>
        <button type="button" className="neutral-btn" onClick={onClose}>Cancel</button></div></form> :
      <div className="button-line"><button className="primary-btn" onClick={answerNow}><PhoneIncoming size={16}/>Answer</button>
        <button className="neutral-btn" onClick={() => setEditing(true)}>Reschedule</button>
        <button className="text-btn" onClick={onClose}>Dismiss</button></div>}
  </dialog>;
}

export function useRingAlerts(ringId?: string, disabled = false) {
  const ctx = useRef<AudioContext | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [error, setError] = useState("");
  const [notificationAccess, setNotificationAccess] = useState(() => "Notification" in window && Notification.permission === "granted");
  useEffect(() => {
    if (disabled) return;
    const arm = () => {
      try { ctx.current ??= new AudioContext(); void ctx.current.resume().catch(() => {}); }
      catch { /* The visual ring remains available without audio. */ }
    };
    window.addEventListener("pointerdown", arm, { once: true, passive: true });
    window.addEventListener("keydown", arm, { once: true });
    return () => {
      window.removeEventListener("pointerdown", arm); window.removeEventListener("keydown", arm);
      void ctx.current?.close().catch(() => {}); ctx.current = null;
    };
  }, [disabled]);
  async function enable() {
    setError("");
    try {
      ctx.current ??= new AudioContext();
      const permission = "Notification" in window && Notification.permission === "default"
        ? Notification.requestPermission().catch(() => "denied") : Promise.resolve("Notification" in window ? Notification.permission : "denied");
      await ctx.current.resume(); setEnabled(ctx.current.state === "running");
      setNotificationAccess(await permission === "granted");
    } catch (e) { setError(errorMessage(e)); }
  }
  useEffect(() => {
    if (!ringId) return;
    let notice: Notification | undefined;
    if (notificationAccess && document.hidden) {
      try { notice = new Notification("Incoming scheduled call from Vylkor Desk", { tag: "vylkor-" + ringId }); notice.onclick = () => window.focus(); }
      catch { /* Some mobile browsers display the in-app dialog only. */ }
    }
    const audio = ctx.current;
    function chime() {
      if (!audio || audio.state !== "running") return;
      [554, 659].forEach((frequency, n) => {
        const osc = audio.createOscillator(), gain = audio.createGain(), at = audio.currentTime + n * .18;
        osc.frequency.value = frequency; gain.gain.setValueAtTime(.0001, at);
        gain.gain.exponentialRampToValueAtTime(.045, at + .04);
        gain.gain.exponentialRampToValueAtTime(.0001, at + .28);
        osc.connect(gain).connect(audio.destination); osc.start(at); osc.stop(at + .3);
        osc.onended = () => { osc.disconnect(); gain.disconnect(); };
      });
    }
    chime(); const timer = window.setInterval(chime, 5500);
    return () => { window.clearInterval(timer); notice?.close(); };
  }, [enabled, notificationAccess, ringId]);
  return { enabled, enable, error };
}
