import type { HandoffItem } from "./session";
import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { BellRing, Check, CheckCircle2, ClipboardList, MapPinned, Phone } from "lucide-react";
import { safeProofUrl } from "./Proof";
import { useDeskData } from "./operations";
import type { Items, Job } from "./operations";
import { errorMessage, request, visitTime } from "./session";
import Supervisor from "./Supervisor";

const stages = ["Assigned", "En Route", "Arrived", "Diagnosing", "Resolved"];
function Stepper({ status }: { status: string }) {
  const current = stages.indexOf(status);
  return <ol className="visit-stages" aria-label="Visit progress">{stages.map((stage, index) =>
    <li key={stage} aria-current={stage === status ? "step" : undefined}
      data-done={index <= current}><i>{index < current ? <Check size={11}/> : index + 1}</i>{stage}</li>)}</ol>;
}
function TechnicianJob({ job, onChanged }: { job: Job; onChanged: () => void }) {
  const [otp, setOtp] = useState("");
  const [note, setNote] = useState("");
  const [mailState, setMailState] = useState("");
  const draft = useRef({text: "", id: ""});
  const [parts, setParts] = useState(String(job.partsCost ?? 0));
  const [service, setService] = useState(String(job.serviceCost ?? 0));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const current = stages.indexOf(job.status);
  const next = current >= 0 ? stages[current + 1] : undefined;
  const maps = safeProofUrl(job.mapsUrl);
  async function advance(e: FormEvent) {
    e.preventDefault();
    if (busy || !next) return;
    setBusy(true); setError("");
    const closing = next === "Resolved";
    try {
      await request("/api/technician/jobs/" + encodeURIComponent(job.reference) + "/status", {
        data: { status: next, ...(closing ? { otp, partsCost: Number(parts), serviceCost: Number(service) } : {}) },
      });
      setOtp(""); onChanged();
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function emailCustomer(e: FormEvent) {
    e.preventDefault();
    if (busy || !note.trim()) return;
    setBusy(true); setMailState("");
    if (draft.current.text !== note) draft.current = {text: note, id: crypto.randomUUID()};
    try {
      await request("/api/technician/jobs/" + encodeURIComponent(job.reference) + "/message", {
        data: {text: note, requestId: draft.current.id}
      });
      setMailState("Email sent to the customer."); setNote(""); draft.current = {text: "", id: ""};
    } catch (err) { setMailState(errorMessage(err)); } finally { setBusy(false); }
  }
  async function retryReceipt() {
    if (busy) return;
    setBusy(true); setError("");
    try {
      await request("/api/technician/jobs/" + encodeURIComponent(job.reference) + "/receipt", { data: {} });
      onChanged();
    } catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
  }
  return <article className="card ops-card"><div className="ops-item-heading"><h2>{job.appliance || "Service visit"}</h2>
    <span className="status-pill">{job.status}</span></div><small>{job.reference}{job.ticketId && " · " + job.ticketId}</small>
    <p><strong>{job.customerName}</strong>{job.slot && " · " + visitTime(job.slot)}</p><p>{job.issue}</p>
    {job.iotDevice && <aside className="iot-job"><strong>Connected Devices · {job.iotDevice.name}</strong>
      <span>{[job.iotDevice.source, job.iotDevice.faultCodes?.length ? "Fault " + job.iotDevice.faultCodes.join(", ") : "", job.iotDevice.voltageV != null ? job.iotDevice.voltageV + " V" : "", job.iotDevice.powerWatts != null ? job.iotDevice.powerWatts + " W" : "", job.iotDevice.coilTempC != null ? "Coil " + job.iotDevice.coilTempC + " °C" : ""].filter(Boolean).join(" · ")}</span>
      {job.iotDevice.observedAt && <small>Recorded {new Date(job.iotDevice.observedAt).toLocaleString()}</small>}</aside>}
    <div className="button-line">{job.phone && /^\+[1-9]\d{7,14}$/.test(job.phone) && <a className="neutral-btn" href={"tel:" + job.phone}>
      <Phone size={15}/>Call customer</a>}{maps && <a href={maps} target="_blank" rel="noreferrer" className="neutral-btn"><MapPinned size={15}/>Navigate in Google Maps</a>}</div>
    <Stepper status={job.status}/>
    {next && <form className="ops-form" onSubmit={emailCustomer}>
      <label>Customer email update<textarea maxLength={2000} value={note} onChange={e => setNote(e.target.value)} required/></label>
      <button type="submit" disabled={busy || !note.trim()} className="neutral-btn">Email customer</button>
      {mailState && <p role="status">{mailState}</p>}
    </form>}
    {job.status === "Resolved" && job.receiptStatus === "pending" &&
      <div className="note"><p>Workspace updates pending.</p><button className="neutral-btn" onClick={() => void retryReceipt()} disabled={busy}>
        {busy ? "Retrying…" : "Retry service receipt"}</button>{error && <p role="alert">{error}</p>}</div>}
    {next && <form className="ops-form" onSubmit={advance}>
      {next === "Resolved" && <><div className="ops-field-row"><label>Parts cost (₹)
        <input required type="number" min="0" max="10000000" step="0.01" value={parts} onChange={e => setParts(e.target.value)}/></label>
        <label>Service cost (₹)<input required type="number" min="0" max="10000000" step="0.01" value={service} onChange={e => setService(e.target.value)}/></label></div>
        <label>Customer completion OTP<input required inputMode="numeric" autoComplete="off" pattern="[0-9]{4}" maxLength={4}
          type="password" value={otp} onChange={e => setOtp(e.target.value.replace(/\D/g, ""))}/></label></>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="primary-btn" disabled={busy}><CheckCircle2 size={16}/>
        {busy ? "Updating…" : next === "Resolved" ? "Resolve visit & issue invoice" : "Mark " + next}</button>
    </form>}
  </article>;
}
export function CustomerJobs() {
  const { data, error } = useDeskData<Items<Job>>("/api/me/jobs", "stream");
  if (!data?.items.length && !error) return null;
  return <section className="card ops-card"><h2><ClipboardList size={19}/> Field service progress</h2>
    {error && <p role="status">{error}</p>}
    <ul className="ops-list">{data?.items.map(job => <li key={job.reference}><strong>{job.appliance || "Service visit"}</strong>
      <p>{job.reference} · {job.status}{job.slot && " · " + visitTime(job.slot)}</p><Stepper status={job.status}/>
      {job.completionOtp && job.status !== "Resolved" && <details className="otp-details"><summary>Show my completion OTP</summary>
        <p>Share this code with the assigned technician after you approve the completed work.</p>
        <strong className="phone-code">{job.completionOtp}</strong></details>}
    </li>)}</ul>
  </section>;
}
export function Technician({ initialRef }: { initialRef: string }) {
  const jobs = useDeskData<Items<Job>>("/api/technician/jobs", "poll");
  const [queue, setQueue] = useState(!!initialRef);
  const [waiting, setWaiting] = useState<HandoffItem | null>(null);
  return <>
    <div className="page-intro"><h1>Technician portal</h1><p>Manage assigned visits and email customers about their cases.</p></div>
    <div className="ops-tabs" aria-label="Technician views"><button aria-pressed={!queue} onClick={() => setQueue(false)}>Assigned visits</button>
      <button aria-pressed={queue} onClick={() => setQueue(true)}>Technical specialist queue</button></div>
    <div hidden={!queue}><Supervisor initialRef={initialRef} technician onWaiting={setWaiting}/></div>
    {!queue && <>
      {waiting && <div className="handoff-note" role="status"><BellRing size={19}/><div><strong>New technical specialist case</strong>
        {waiting.priority === "urgent" && <span className="priority-badge">HIGH PRIORITY · URGENT</span>}
        <p>{waiting.ref}</p></div><button className="neutral-btn" onClick={() => setQueue(true)}>Open queue</button></div>}
      {jobs.error && <p className="error-text" role="alert">{jobs.error}</p>}
      {!jobs.data ? !jobs.error && <p>Loading assigned visits…</p> : !jobs.data.items.length ? <section className="card ops-card">
        <h2><ClipboardList size={19}/> No assigned visits</h2><p>Your assigned service visits will appear here.</p></section> :
        jobs.data.items.map(job => <TechnicianJob key={job.reference} job={job} onChanged={jobs.refresh}/>)}</>}
  </>;
}
