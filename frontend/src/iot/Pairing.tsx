import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Cable, KeyRound, Radio, MonitorSmartphone, X } from "lucide-react";
import { errorMessage, request } from "../session";
import { applianceTypes, deviceName, modes, registryPath, type Mode, type Registration } from "./model";

export function Dialog({title, children, close}: {title: string; children: ReactNode; close: () => void}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = ref.current;
    const previous = document.activeElement;
    dialog?.showModal();
    return () => {
      dialog?.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);
  return <dialog className="iot-dialog" ref={ref} aria-labelledby={id} onCancel={e => {e.preventDefault(); close();}}>
    <div className="iot-modal-head"><h2 id={id}>{title}</h2><button aria-label="Close dialog" className="iot-icon-btn" onClick={close}><X size={19}/></button></div>{children}
  </dialog>;
}

export function KeyDelivery({result, close}: {result: Registration; close: () => void}) {
  const [status, setStatus] = useState("");
  return <Dialog title="Save your device key" close={close}><p className="iot-description">{deviceName(result.device)} is paired. Copy this key now and store it with your bridge credentials. Closing this window hides it permanently.</p>
    <label className="iot-field"><span>Device API key</span><input readOnly autoComplete="off" spellCheck={false} value={result.apiKey} onFocus={e => e.target.select()}/></label>
    <div className="iot-actions"><button className="iot-primary" onClick={async () => {
      try {await navigator.clipboard.writeText(result.apiKey); setStatus("Device key copied.");}
      catch {setStatus("Select the key above and use your device’s Copy command.");}
    }}><KeyRound size={15}/>Copy key</button><button className="iot-secondary" onClick={close}>Done</button></div>
    <p role="status" className="iot-hint">{status}</p></Dialog>;
}

export function Pairing({complete, close, initialProbe = false}: {complete: (r: Registration) => void; close: () => void; initialProbe?: boolean}) {
  const [appliance, setAppliance] = useState("AC");
  const [mode, setMode] = useState<Mode>("wifi");
  const [brand,setBrand] = useState("");
  const [irControls,setIrControls] = useState(false);
  const [probe, setProbe] = useState(initialProbe);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [commissioned, setCommissioned] = useState(false);
  const canCycle = mode === "wifi" && !probe && ["television", "air cooler and fans"].includes(appliance);
  const allowedIR = mode === "ir" && ["AC","television","air cooler and fans"].includes(appliance)
    && (probe || ["lg","samsung","sony","daikin","voltas","whirlpool","bosch","panasonic","hitachi","mitsubishi","haier"].includes(brand.trim().toLowerCase()));
  const irCapabilities = ["RUN_DIAGNOSTICS","SOFT_RESET","IR_POWER_TOGGLE",
    ...(appliance === "AC" ? ["IR_SET_TEMP","IR_SET_MODE"] : []),
    ...(appliance !== "television" ? ["IR_SET_FAN_SPEED"] : [])];
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    const fields = Object.fromEntries(["brand","model","room"].map(k => [k, String(form.get(k) || "").trim()]));
    if (Object.values(fields).some(v => !v)) {setError("Enter a brand, model and room."); return;}
    setBusy(true); setError("");
    try {
      const result = await request<Registration>(registryPath, {data: {...fields, appliance, bridgeMode: mode, probe,
        ...(allowedIR && irControls ? {capabilities:irCapabilities} : {}),
        ...(canCycle && commissioned ? {capabilities:["RUN_DIAGNOSTICS","SOFT_RESET","POWER_CYCLE"]} : {})}});
      complete(result);
    } catch (cause) {setError(errorMessage(cause)); setBusy(false);}
  }
  return <Dialog title={initialProbe ? "Pair a test probe" : "Pair an appliance"} close={() => {if (!busy) close();}}>
    <form onSubmit={submit}><div className="iot-form-grid">
      <label className="iot-field"><span>Appliance category</span><select value={appliance} disabled={probe} onChange={e => {setAppliance(e.target.value); setCommissioned(false);}}>{applianceTypes.map(([v,label]) => <option key={v} value={v}>{label}</option>)}</select></label>
      <label className="iot-field"><span>Brand</span><input name="brand" value={brand} onChange={e => {setBrand(e.target.value);setIrControls(false);}} list="iot-brands" required maxLength={60} placeholder="e.g. LG"/></label>
      <datalist id="iot-brands">{["LG","Samsung","Daikin","Voltas","Whirlpool","Bosch","Sony","Generic"].map(x => <option key={x} value={x}/>)}</datalist>
      <label className="iot-field"><span>Model</span><input name="model" required maxLength={80} placeholder={probe ? "e.g. AC test probe" : "e.g. Dual Inverter"}/></label>
      <label className="iot-field"><span>Room name</span><input name="room" required maxLength={80} placeholder="e.g. Living room"/></label>
    </div><fieldset className="iot-modes"><legend>Bridge mode</legend>{(Object.keys(modes) as Mode[]).map(k => {
      const Icon = k === "wifi" ? Radio : k === "ir" ? Cable : MonitorSmartphone;
      return <label key={k}><input type="radio" name="bridgeMode" checked={mode === k} disabled={probe && k === "browser"} onChange={() => {setMode(k); setCommissioned(false); setIrControls(false);}}/><Icon size={16}/>{modes[k]}</label>;
    })}</fieldset>
    <label className="iot-check"><input type="checkbox" checked={probe} onChange={e => {setProbe(e.target.checked); if (e.target.checked) {setAppliance("AC"); if (mode === "browser") setMode("wifi");}}}/>Use as a test probe with simulated AC readings</label>
    {allowedIR && <label className="iot-check"><input type="checkbox" checked={irControls} onChange={e => setIrControls(e.target.checked)}/>Enable compatible IR controls for this bridge and model.</label>}
    {canCycle && <label className="iot-check"><input type="checkbox" checked={commissioned} onChange={e => setCommissioned(e.target.checked)}/>My compatible, commissioned bridge supports a power cycle for this appliance.</label>}
    {error && <p className="iot-error" role="alert">{error}</p>}<div className="iot-actions"><button disabled={busy} className="iot-primary">{busy ? "Pairing…" : "Pair device"}</button>
    <button type="button" disabled={busy} className="iot-secondary" onClick={close}>Cancel</button></div></form></Dialog>;
}
