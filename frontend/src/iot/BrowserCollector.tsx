import { useEffect, useState } from "react";
import { MonitorSmartphone } from "lucide-react";
import { errorMessage, request } from "../session";
import { pathFor, type Command, type Device, type Sensors } from "./model";

export function BrowserCollector({device, refresh}: {device: Device; refresh: () => void}) {
  const [running, setRunning] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    if (!running || !device.keyActive) return;
    const stop = new AbortController();
    let clock = performance.now();
    let boot = crypto.randomUUID();
    let timer: number;
    const executions = new Map<string, {executionId: string; bootId: string; measuredAtMs: number; readings: Sensors}>();
    function sample(): Sensors {
      const rtt = (navigator as Navigator & {connection?: {rtt?: number}}).connection?.rtt;
      return {network_online: navigator.onLine, ...(typeof rtt === "number" && rtt >= 0 && rtt <= 60000 ? {network_rtt_ms:rtt} : {}), uptime_s: Math.floor((performance.now() - clock) / 1000), firmware_version: "vylkor-browser-3"};
    }
    async function tick() {
      if (stop.signal.aborted) return;
      try {
        const options = {signal: stop.signal};
        const prefix = pathFor(device.id) + "/commands";
        for (const [id,body] of executions) {
          await request(prefix + "/" + encodeURIComponent(id) + "/ack", {...options, data:body});
          executions.delete(id);
        }
        await request("/api/iot/telemetry", {...options, data: {deviceId: device.id, eventId: crypto.randomUUID(), bootId: boot, measuredAtMs: Date.now(), readings: sample()}});
        const {commands} = await request<{commands: Command[]}>(prefix + "/pending", options);
        for (const c of commands) {
          if (!["RUN_DIAGNOSTICS","SOFT_RESET"].includes(c.type)) continue;
          let payload = executions.get(c.id);
          if (!payload) {
            if (c.type === "SOFT_RESET") {clock = performance.now(); boot = crypto.randomUUID();}
            payload = {bootId: boot, executionId: crypto.randomUUID(), measuredAtMs: Date.now(), readings: sample()};
            executions.set(c.id, payload);
          }
          await request(prefix + "/" + encodeURIComponent(c.id) + "/ack", {...options, data: payload});
          executions.delete(c.id);
        }
        if (!stop.signal.aborted) {setStatus("Last sample delivered at " + new Date().toLocaleTimeString()); setError(""); refresh();}
      } catch (cause) {if (!stop.signal.aborted) setError(errorMessage(cause));}
      if (!stop.signal.aborted) timer = window.setTimeout(tick, 6500);
    }
    void tick();
    return () => {stop.abort(); clearTimeout(timer);};
  }, [running, device.id, device.keyActive, refresh]);
  return <div className="iot-collector"><MonitorSmartphone size={21}/><div><strong>Live browser collector</strong><p>Share this tab’s measured uptime. Network is {navigator.onLine ? "online" : "offline"}.</p>
    {status && <small role="status">{status}</small>}{error && <p className="iot-error" role="alert">{error}</p>}</div>
    <button className="iot-secondary" disabled={!device.keyActive} onClick={() => {setRunning(!running); setError(""); setStatus("");}}>{running ? "Stop collector" : "Start collector"}</button></div>;
}
