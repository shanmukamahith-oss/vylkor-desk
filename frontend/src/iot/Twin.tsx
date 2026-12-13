import { useState, type FormEvent } from "react";
import { Activity, ArrowUpRight, Cable, CircleAlert, Clock3, KeyRound, Radio, ShieldAlert, Terminal } from "lucide-react";
import { request, errorMessage } from "../session";
import { alertLink, bridgeName, deviceName, metrics, pathFor, reading, time, type Detail, type Device, type Registration } from "./model";
import { Dialog } from "./Pairing";
import { Snippets } from "./Snippets";
import { BrowserCollector } from "./BrowserCollector";

const titles: Record<string,string> = {RUN_DIAGNOSTICS:"Run diagnostics",SOFT_RESET:"Soft reset",POWER_CYCLE:"Power cycle",IR_POWER_TOGGLE:"IR power toggle",IR_SET_TEMP:"Set IR temperature",IR_SET_MODE:"Set IR mode",IR_SET_FAN_SPEED:"Set IR fan speed"};
export function StatePill({device}: {device: Device}) {
  const state = device.activeAlert ? "Fault" : device.online ? "Online" : "Offline";
  return <span className={"iot-state " + state.toLowerCase()}><i/>{state}</span>;
}
export function AlertBanner({device, talk}: {device: Device; talk?: () => void}) {
  const alert = device.activeAlert;
  if (!alert) return null;
  const Icon = alert.severity === "CRITICAL_SAFETY" ? ShieldAlert : CircleAlert;
  return <div className={"iot-alert" + (alert.severity === "CRITICAL_SAFETY" ? " critical" : "")}><Icon size={20}/><div>
    <strong>{alert.severity === "CRITICAL_SAFETY" ? "Critical safety alert" : "Proactive fault alert"} · {device.room}</strong>
    <p>{alert.summary || alert.diagnosis || alert.severity.replaceAll("_"," ")}</p>
    {talk ? <button className="iot-inline" onClick={talk}>Talk to Vylkor about this alert <ArrowUpRight size={14}/></button>
    : <a href={alertLink(device)}>Talk to Vylkor about this alert <ArrowUpRight size={14}/></a>}</div></div>;
}
function Queue({detail, refresh}: {detail: Detail; refresh: () => void}) {
  const {device,commands} = detail;
  const [type,setType] = useState("RUN_DIAGNOSTICS");
  const [parameter,setParameter] = useState("");
  const [busy,setBusy] = useState(false);
  const [notice,setNotice] = useState("");
  const [error,setError] = useState("");
  const [retryToken,setRetryToken] = useState<string|null>(null);
  function updateType(next: string) {setType(next); setRetryToken(null); setParameter(next === "IR_SET_TEMP" ? "24" : next === "IR_SET_MODE" ? "cool" : "auto");}
  async function submit(e: FormEvent) {
    e.preventDefault(); if (busy) return;
    const requestId = retryToken || crypto.randomUUID();
    setRetryToken(requestId); setBusy(true); setNotice(""); setError("");
    const parameters = type === "IR_SET_TEMP" ? {temperature_c:Number(parameter)} : type === "IR_SET_MODE" ? {mode:parameter} : type === "IR_SET_FAN_SPEED" ? {fan_speed:parameter} : {};
    try {
      await request(pathFor(device.id) + "/commands", {data:{type,parameters,requestId}});
      setRetryToken(null); setNotice("Command queued. Its execution status appears below."); refresh();
    } catch (cause) {setError(errorMessage(cause));} finally {setBusy(false);}
  }
  return <section className="iot-card"><div className="iot-section-heading"><div className="iot-section-icon"><Terminal/></div><div><h2>Remote commands</h2><p>Follow each request from queue to bridge acknowledgement.</p></div></div>
    <form className="iot-command-form" onSubmit={submit}><label className="iot-field"><span>Command</span><select value={type} onChange={e => updateType(e.target.value)}>{(device.capabilities || []).map(x => <option key={x} value={x}>{titles[x] || x}</option>)}</select></label>
      {type === "IR_SET_TEMP" && <label className="iot-field"><span>Temperature (°C)</span><input required type="number" min="16" max="30" value={parameter} onChange={e => {setParameter(e.target.value); setRetryToken(null);}}/></label>}
      {["IR_SET_MODE","IR_SET_FAN_SPEED"].includes(type) && <label className="iot-field"><span>{type === "IR_SET_MODE" ? "Mode" : "Fan speed"}</span><select value={parameter} onChange={e => {setParameter(e.target.value); setRetryToken(null);}}>{(type === "IR_SET_MODE" ? ["cool","dry","fan","auto"] : ["low","medium","high","auto"]).map(x => <option key={x}>{x}</option>)}</select></label>}
      <button className="iot-secondary" disabled={busy || !device.online || !device.keyActive || (device.safetyLock && type !== "RUN_DIAGNOSTICS")}>{busy ? "Sending…" : "Send command"}</button></form>
    {device.safetyLock && <p className="iot-error">Safety interlock active. Diagnostic inspection is available.</p>}
    {notice && <p role="status" className="iot-result">{notice}</p>}{error && <p role="alert" className="iot-error">{error}</p>}
    <ul className="iot-log">{commands.slice(0,10).map(cmd => <li key={cmd.id}><div><strong>{titles[cmd.type] || cmd.type}</strong><small>{time(cmd.createdAt)}</small></div>
      <div className="iot-log-right"><span>{cmd.status}</span>{cmd.roundTripMs != null && <small>{cmd.roundTripMs} ms round trip</small>}</div></li>)}</ul>
    {!commands.length && <p className="iot-hint">No commands sent yet.</p>}</section>;
}
export function Twin({detail, refresh, registryChanged, keyDelivery}: {detail: Detail; refresh: () => void; registryChanged: () => void; keyDelivery: (r: Registration) => void}) {
  const {device,readings} = detail;
  const [action,setAction] = useState<"rotate-key"|"revoke"|"remove"|null>(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const labels = {"rotate-key":"Rotate key",revoke:"Revoke key",remove:"Remove device"};
  async function manage() {
    if (!action || busy) return;
    setBusy(true); setError("");
    try {
      if (action === "rotate-key") {
        const result = await request<Registration>(pathFor(device.id) + "/rotate-key", {data:{}});
        setAction(null); keyDelivery(result);
      } else if (action === "revoke") {
        await request(pathFor(device.id) + "/revoke", {data:{}}); setAction(null);
      } else {await request(pathFor(device.id), {method:"DELETE"}); setAction(null);}
      registryChanged(); refresh();
    } catch (cause) {setError(errorMessage(cause));} finally {setBusy(false);}
  }
  return <><section className="iot-card iot-twin"><div className="iot-twin-head"><div className="iot-section-heading"><div className="iot-section-icon strong"><Activity/></div><div><h2>{deviceName(device)}</h2><p>{device.room} · {bridgeName(device)}</p></div></div><StatePill device={device}/></div>
    <AlertBanner device={device}/>
    <div className="iot-metrics">{metrics.filter(([k],i) => i < 8 || device.readings?.[k] !== undefined).map(([key,title,unit]) => <div key={key}><span>{title}</span><strong>{reading(device.readings?.[key],unit)}</strong></div>)}</div>
    <div className="iot-timestamps"><span><Radio size={14}/>Last Pub/Sub event <b>{time(device.lastPubsubAt)}</b></span><span><Clock3 size={14}/>Last sample <b>{time(device.lastSeenAt)}</b></span></div>
    {device.bridgeMode === "browser" && !device.probe && <BrowserCollector device={device} refresh={refresh}/>}</section>
    <Queue detail={detail} refresh={refresh}/><details className="iot-card iot-history"><summary><Activity size={18}/> Recent telemetry <small>{readings.length} readings</small></summary>
    <ol className="iot-log">{readings.map(row => <li key={row.id}><div><strong>{time(row.measuredAtMs)}</strong><small>{Object.entries(row.readings || {}).map(([k,v]) => k.replaceAll("_"," ") + " " + reading(v)).join(" · ")}</small></div></li>)}</ol>{!readings.length && <p className="iot-hint">Waiting for the first measurement.</p>}</details>
    <Snippets device={device}/><details className="iot-card iot-management"><summary><KeyRound size={18}/> Device access</summary><p className="iot-hint"><Cable size={13}/> {device.id} · Key {device.keyActive ? "active" : "revoked"}</p>
      <div className="iot-actions">{(["rotate-key","revoke","remove"] as const).map(x => <button key={x} className="iot-secondary" disabled={x === "revoke" && !device.keyActive} onClick={() => {setError("");setAction(x);}}>{labels[x]}</button>)}</div></details>
    {action && <Dialog title={labels[action] + "?"} close={() => {if (!busy) setAction(null);}}><p className="iot-description">{action === "remove" ? "This removes the paired device from your registry and retires its bridge credential." : action === "revoke" ? "The bridge will lose access until you issue and install a new key." : "The previous key will expire. Install the new key on your bridge to reconnect."}</p>
      {error && <p className="iot-error" role="alert">{error}</p>}<div className="iot-actions"><button disabled={busy} className="iot-primary" onClick={manage}>{busy ? "Working…" : labels[action]}</button>
        <button disabled={busy} className="iot-secondary" onClick={() => setAction(null)}>Cancel</button></div></Dialog>}</>;
}
