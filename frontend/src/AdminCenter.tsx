import { useState } from "react";
import type { FormEvent } from "react";
import { CalendarDays, ClipboardList, Gauge, Settings2, ShieldCheck, Users } from "lucide-react";
import { CallbackList } from "./Callbacks";
import type { Callback, Items, Job } from "./operations";
import { useDeskData } from "./operations";
import { errorMessage, request, visitTime } from "./session";
import type { Role } from "./session";

type Staff = { email: string; role: Role };
type Settings = { refundThreshold: number; workingStart: string; workingEnd: string; staff: Staff[];
  metrics: { calls: number; completed: number; knownOutcomes: number; fixed: number;
    firstContactFixPct: number | null; meanLatencyMs: number | null } };
function Policies({ settings, onSave }: { settings: Settings; onSave: () => void }) {
  const [threshold, setThreshold] = useState(String(settings.refundThreshold));
  const [start, setStart] = useState(settings.workingStart), [end, setEnd] = useState(settings.workingEnd);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [saved, setSaved] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError(""); setSaved(false);
    try {
      await request("/api/admin/settings", { method: "PUT", data: { refundThreshold: Number(threshold), workingStart: start, workingEnd: end } });
      onSave(); setSaved(true);
    } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
  }
  return <form className="card ops-card ops-form" onSubmit={submit}><h2><Settings2 size={19}/> Service policies</h2>
    <label>Escalate refunds above (₹)<input required type="number" min="0" step="1" value={threshold} onChange={e => setThreshold(e.target.value)}/></label>
    <div className="ops-field-row"><label>Opening time (IST)<input required type="time" value={start} onChange={e => setStart(e.target.value)}/></label>
      <label>Closing time (IST)<input required type="time" value={end} onChange={e => setEnd(e.target.value)}/></label></div>
    {error && <p className="error-text" role="alert">{error}</p>}{saved && <p className="success-note" role="status">Service policies saved.</p>}
    <button className="primary-btn" disabled={busy}>{busy ? "Saving…" : "Save service policies"}</button>
  </form>;
}
function StaffRoles({ staff, onSave }: { staff: Staff[]; onSave: () => void }) {
  const [email, setEmail] = useState(""), [role, setRole] = useState<Role>("technician");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await request("/api/admin/staff", { method: "PUT", data: { email: email.trim(), role } });
      onSave(); setNotice("Role updated for " + email.trim() + "."); setEmail("");
    } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
  }
  return <section className="card ops-card"><h2><Users size={19}/> Staff roles</h2>
    <p>Assign a role to a Google account. Choosing customer removes staff access.</p>
    <ul className="ops-list">{staff.map(person => <li key={person.email}><div className="ops-item-heading">
      <span>{person.email}</span><span className="status-pill">{person.role}</span></div></li>)}</ul>
    <form className="ops-form" onSubmit={submit}><label>Staff Google email<input required type="email" value={email} onChange={e => setEmail(e.target.value)}/></label>
      <label>Access role<select value={role} onChange={e => setRole(e.target.value as Role)}>
        {["customer", "technician", "supervisor", "admin"].map(r => <option key={r} value={r}>{r}</option>)}</select></label>
      {error && <p className="error-text" role="alert">{error}</p>}{notice && <p className="success-note" role="status">{notice}</p>}
      <button className="primary-btn" disabled={busy}>{busy ? "Updating…" : "Update role"}</button></form></section>;
}
function AssignJob({ job, staff, onSave }: { job: Job; staff: Staff[]; onSave: () => void }) {
  const [email, setEmail] = useState(job.technicianEmail || "");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); if (!email || busy) return;
    setBusy(true); setError("");
    try { await request("/api/admin/jobs/" + encodeURIComponent(job.reference) + "/assign", { data: { email } }); onSave(); }
    catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  }
  return <li><div className="ops-item-heading"><strong>{job.appliance || job.reference}</strong><span className="status-pill">{job.status}</span></div>
    <p>{job.reference}{job.slot && " · " + visitTime(job.slot)}</p>{job.technicianEmail && <p>Assigned to {job.technicianEmail}</p>}
    {["assigned", "scheduled", "booked", "confirmed", "unassigned", "pending"].includes(job.status.toLowerCase()) &&
      <form className="ops-inline" onSubmit={submit}><label>Assigned technician<select required value={email} onChange={e => setEmail(e.target.value)}>
        <option value="">Select technician</option>{staff.filter(s => ["technician", "supervisor", "admin"].includes(s.role))
          .map(s => <option key={s.email}>{s.email}</option>)}</select></label>
        <button className="neutral-btn" disabled={busy || !email || email === job.technicianEmail}>Assign</button></form>}
    {error && <p className="error-text" role="alert">{error}</p>}</li>;
}
function QaCleanup() {
  const qa = useDeskData<Items<{ kind: string; reference: string }>>("/api/admin/qa");
  const [confirm, setConfirm] = useState(false), [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""), [error, setError] = useState("");
  async function clean() {
    if (busy) return; setBusy(true); setError("");
    try {
      const result = await request<{ removed: number }>("/api/admin/qa/cleanup", { data: {} });
      setMessage(result.removed + " matching QA records removed."); setConfirm(false); qa.refresh();
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  }
  return <section className="card ops-card"><h2><ShieldCheck size={19}/> QA data cleanup</h2>
    <p>Review owner test records matched by the service before cleanup.</p>
    {qa.data && <p>{qa.data.items.length} matching records</p>}
    {!!qa.data?.items.length && <><ul className="ops-list">{qa.data.items.map(r =>
      <li key={r.kind + r.reference}>{r.kind} · {r.reference}</li>)}</ul>
      {confirm ? <div className="button-line"><button className="neutral-btn" onClick={() => void clean()} disabled={busy}>Confirm removal of matching QA records</button>
        <button className="text-btn" onClick={() => setConfirm(false)} disabled={busy}>Cancel</button></div> :
        <button className="neutral-btn" onClick={() => setConfirm(true)}>Review cleanup</button>}</>}
    {(qa.error || error) && <p className="error-text" role="alert">{qa.error || error}</p>}{message && <p role="status">{message}</p>}</section>;
}
export default function AdminCenter({ admin }: { admin: boolean }) {
  const settings = useDeskData<Settings>("/api/admin/settings", "poll");
  const jobs = useDeskData<Items<Job>>("/api/admin/jobs", "poll");
  const callbacks = useDeskData<Items<Callback>>("/api/admin/callbacks", "poll");
  const [ringNote, setRingNote] = useState("");
  const s = settings.data, m = s?.metrics;
  return <><div className="page-intro"><h1>Admin Control Center</h1><p>Monitor service outcomes, schedule callbacks and coordinate field visits.</p></div>
    {settings.error && <p className="error-text" role="alert">{settings.error}</p>}
    <section className="card ops-card"><h2><Gauge size={20}/> Service performance</h2><dl className="ops-metrics">
      {[
        ["Calls", m?.calls ?? "—"], ["Completed", m?.completed ?? "—"],
        ["First-contact fix", m?.firstContactFixPct != null ? m.firstContactFixPct + "%" : "Awaiting outcomes"],
        ["Mean latency", m?.meanLatencyMs != null ? Math.round(m.meanLatencyMs) + " ms" : "Awaiting samples"],
      ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></section>
    <div className="ops-columns"><div><CallbackList items={callbacks.data?.items} error={callbacks.error} onRing={async c => {
      await request("/api/admin/callbacks/" + encodeURIComponent(c.id) + "/ring", { data: {} });
      setRingNote("Ring request sent for " + c.appliance + "."); callbacks.refresh();
    }}/>{ringNote && <p className="success-note" role="status">{ringNote}</p>}</div>
    <section className="card ops-card"><h2><ClipboardList size={19}/> Field assignment queue</h2>
      {jobs.error && <p role="alert">{jobs.error}</p>}
      {jobs.data && (jobs.data.items.length ? <ul className="ops-list">{jobs.data.items.map(job =>
        <AssignJob job={job} key={job.reference} staff={s?.staff ?? []} onSave={jobs.refresh}/>)}</ul> : <p>No visits in the queue.</p>)}</section></div>
    {s && (admin ? <><div className="ops-columns"><Policies settings={s} onSave={settings.refresh}/><StaffRoles staff={s.staff} onSave={settings.refresh}/></div><QaCleanup/></> :
      <section className="card ops-card"><h2><CalendarDays size={19}/> Service policies</h2><p>Working hours {s.workingStart}–{s.workingEnd} IST · Refund escalation above ₹{s.refundThreshold}</p></section>)}
  </>;
}
