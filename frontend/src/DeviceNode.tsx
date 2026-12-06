import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, Cable, Cpu, Radio, RotateCcw, Thermometer } from "lucide-react";
import { errorMessage, request } from "./session";
import "./device-node.css";

type Kind = "browser" | "hardware";
type Operation = "diagnose" | "soft_reset";
type Reading = string[] | number | boolean;
type Sample = { bootId: string; measuredAtMs: number; sensors: Record<string, Reading> };
type Command = { id: string; operation: Operation; until: number };
type NodeView = {
  id: string; appliance: string; kind: Kind; online: boolean;
  sample?: Sample | null; sourceMode: string;
  lastCommand?: { id: string; operation: Operation; completedAt: number; sample: Sample };
};
type List = { devices: NodeView[]; categories: string[]; linkedNest: boolean };
const measures = [
  ["ambientC", "Ambient temperature", "°C"], ["coilC", "Coil temperature", "°C"],
  ["compressorAmps", "Compressor current", "A"], ["refrigerantKpa", "Refrigerant pressure", "kPa"],
  ["wifiRssiDbm", "Wi-Fi RSSI", "dBm"], ["errorCodes", "Fault codes", ""],
  ["uptimeSeconds", "Collector uptime", "s"], ["networkOnline", "Network connection", ""],
  ["networkRttMs", "Estimated network round trip", "ms"],
] as const;

function valueLabel(val: Reading | undefined, unit: string) {
  if (val === undefined) return "No reading";
  if (Array.isArray(val)) return val.length ? val.join(", ") : "Clear";
  if (typeof val === "boolean") return val ? "Online" : "Offline";
  return val.toLocaleString(undefined, { maximumFractionDigits: 2 }) + (unit ? " " + unit : "");
}
function sampleTime(ms: number) {
  return new Date(ms).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export default function DeviceNode() {
  const [appliance, setAppliance] = useState("AC");
  const [devices, setDevices] = useState<NodeView[]>([]);
  const [categories, setCategories] = useState<string[]>(["AC"]);
  const [kind, setKind] = useState<Kind>("browser");
  const [linkedNest, setLinkedNest] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [credential, setCredential] = useState("");
  const stop = useRef<(() => void) | null>(null);
  const live = useRef(false);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const res = await request<List>("/api/devices?appliance=" + encodeURIComponent(appliance), { signal });
    if (signal?.aborted) return;
    setDevices(res.devices);
    setCategories(res.categories);
    setLinkedNest(res.linkedNest);
  }, [appliance]);
  useEffect(() => {
    const ctl = new AbortController();
    const load = () => { if (!document.hidden && !live.current)
      void refresh(ctl.signal).catch(e => { if (!ctl.signal.aborted) setError(errorMessage(e)); }); };
    load();
    const interval = window.setInterval(load, 8000);
    return () => { ctl.abort(); window.clearInterval(interval); stop.current?.(); };
  }, [refresh]);
  const selected = devices.find(n => n.kind === kind);
  const merge = (view: NodeView) => setDevices(previous => [...previous.filter(n => n.id !== view.id), view]);

  async function connect() {
    setBusy(true); setError(""); setNotice("");
    try {
      const node = await request<NodeView>("/api/devices/enroll", { data: { appliance, kind: "browser" } });
      merge(node);
      const address = new URL("/ws/device-node/" + node.id, location.href);
      address.protocol = address.protocol === "https:" ? "wss:" : "ws:";
      let socket: WebSocket | null = null, timer = 0, retry = 0, retryCount = 0, closed = false;
      let bootId = crypto.randomUUID(), started = performance.now(), lastId = "", lastStamp = 0;
      const publish = (ack?: string) => {
        if (socket?.readyState !== WebSocket.OPEN) return;
        const network = (navigator as Navigator & { connection?: { rtt?: number } }).connection;
        const rtt = network?.rtt;
        const sensors = { uptimeSeconds: Math.max(0, (performance.now() - started) / 1000),
          networkOnline: navigator.onLine, ...(typeof rtt === "number" && rtt >= 0 ? { networkRttMs: rtt } : {}) };
        lastStamp = Math.max(Date.now(), lastStamp + 1);
        socket.send(JSON.stringify({ bootId, measuredAtMs: lastStamp, sensors, ...(ack ? { ack } : {}) }));
      };
      const startCollector = () => {
        window.clearInterval(timer);
        timer = window.setInterval(() => publish(), 12000);
      };
      const dial = () => {
        if (closed) return;
        socket = new WebSocket(address);
        socket.onopen = () => { retryCount = 0; live.current = true; setPublishing(true); setBusy(false); setError(""); publish(); startCollector(); };
        socket.onmessage = event => {
          const { node: view, command } = JSON.parse(event.data) as { node: NodeView; command: Command | null };
          merge(view);
          if (!command || command.until * 1000 < Date.now()) return;
          if (command.id !== lastId) {
            lastId = command.id;
            if (command.operation === "soft_reset") {
              window.clearInterval(timer);
              bootId = crypto.randomUUID(); started = performance.now();
              startCollector();
            }
          }
          publish(command.id);
        };
        socket.onclose = event => {
          window.clearInterval(timer); live.current = false;
          if (closed) return;
          if (event.code === 1008 || retryCount >= 4) {
            stop.current?.(); setError("The node could not connect. Check your sign-in and whether another tab is already publishing.");
          } else {
            setNotice("Reconnecting the telemetry node…");
            retry = window.setTimeout(dial, Math.min(1000 * 2 ** retryCount++, 8000));
          }
        };
      };
      stop.current = () => {
        closed = true; live.current = false;
        window.clearInterval(timer); window.clearTimeout(retry);
        if (socket && socket.readyState < WebSocket.CLOSING) socket.close(1000);
        stop.current = null; setPublishing(false); setBusy(false); setNotice("");
      };
      dial();
    } catch (e) { setError(errorMessage(e)); setBusy(false); }
  }
  async function issueKey() {
    setError(""); setBusy(true); setCredential(""); setNotice("");
    try {
      const res = await request<NodeView & { deviceToken: string }>("/api/devices/enroll", { data: { appliance, kind: "hardware" } });
      merge(res); setCredential(res.deviceToken);
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  }
  async function command(operation: Operation) {
    if (!selected) return;
    setBusy(true); setError(""); setNotice(operation === "diagnose" ? "Waiting for fresh measurements…" : "Waiting for the collector to restart…");
    try {
      const res = await request<{ confirmation: string }>("/api/devices/" + selected.id + "/commands", {
        data: { operation, requestId: crypto.randomUUID(), requestedAtMs: Date.now() },
      });
      setNotice(res.confirmation); await refresh();
    } catch (e) { setError(errorMessage(e)); setNotice(""); } finally { setBusy(false); }
  }
  const sample = selected?.sample;
  return <section className="node-space" aria-labelledby="device-heading">
    <div className="node-title"><Cpu aria-hidden="true"/><h1 id="device-heading">Connected device node</h1></div>
    <p>Connect this browser as a telemetry collector, or pair a sensor controller to stream appliance measurements.</p>
    <div className="node-settings">
      <label>Appliance<select value={appliance} disabled={publishing || busy} onChange={e => {
        setAppliance(e.target.value); setDevices([]); setCredential(""); setNotice(""); setError("");
      }}>{categories.map(n => <option key={n}>{n}</option>)}</select></label>
      <label>Telemetry source<select value={kind} disabled={publishing || busy} onChange={e => {
        setKind(e.target.value as Kind); setCredential(""); setNotice(""); setError("");
      }}><option value="browser">Browser collector</option><option value="hardware">Sensor controller</option></select></label>
    </div>
    {linkedNest && <p>A Google SDM device is linked to this appliance. Ask the service desk for its current readings.</p>}
    <div className="node-card">
      <div className="node-card-head"><h2><Radio size={19}/> {kind === "browser" ? "Browser collector" : "Sensor controller"}</h2>
        <span className={"node-status" + (selected?.online ? " online" : "")}>{selected?.online ? "Online" : "Offline"}</span></div>
      <p>{kind === "browser" ? "This tab measures its own uptime and network status. Equipment readings come from a paired sensor controller." :
        "Post time-stamped readings with a device-bound key. Each response carries any pending command for the controller to acknowledge."}</p>
      {sample && <div className="node-source">{selected?.sourceMode} <span>· Last sample {sampleTime(sample.measuredAtMs)}</span></div>}
      <div className="node-buttons">
        {kind === "browser" ? <button className="primary-btn" disabled={busy || (!publishing && selected?.online)} onClick={publishing ? () => {
          stop.current?.(); setDevices(old => old.map(n => n.kind === "browser" ? { ...n, online: false } : n));
        } : connect}><Cable size={16}/>{publishing ? "Disconnect this browser" : "Connect this browser"}</button>
          : <button className="primary-btn" disabled={busy} onClick={issueKey}>{selected ? "Replace sensor key" : "Pair sensor controller"}</button>}
        <button disabled={busy || !selected?.online} onClick={() => command("diagnose")}><Activity size={16}/>Run diagnostics</button>
        <button disabled={busy || !selected?.online} onClick={() => command("soft_reset")}><RotateCcw size={16}/>Restart collector</button>
      </div>
      {kind === "hardware" && selected && <div className="node-endpoint"><label>Telemetry endpoint<code>{location.origin}/api/devices/{selected.id}/telemetry</code></label>
        {credential && <><label>24-hour sensor key<input aria-label="24-hour sensor key" readOnly type="password" value={credential} autoComplete="off"/></label>
          <button onClick={() => { void navigator.clipboard.writeText(credential).then(() => { setNotice("Sensor key copied."); }).catch(() => setError("Select and copy the key from the field.")); }}>Copy key</button>
          <button onClick={() => setCredential("")}>Hide key</button></>}</div>}
      {error && <p role="alert" className="error-text">{error}</p>}
      {notice && <p role="status" className="node-notice">{notice}</p>}
    </div>
    <div className="node-card"><h2><Thermometer size={19}/>Reported measurements</h2>
      <dl className="node-readings">{measures.map(([key, label, unit]) => <div key={key}><dt>{label}</dt><dd className={sample?.sensors[key] === undefined ? "absent" : undefined}>{valueLabel(sample?.sensors[key], unit)}</dd></div>)}</dl>
    </div>
    {selected?.lastCommand && <p className="node-receipt" role="status">Last confirmed {selected.lastCommand.operation === "soft_reset" ? "collector restart" : "diagnosis"} · {sampleTime(1000 * selected.lastCommand.completedAt)} · <code>{selected.lastCommand.id}</code></p>}
  </section>;
}
