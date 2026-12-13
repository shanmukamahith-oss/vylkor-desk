import { useRef, useState } from "react";
import { CheckCheck, CircleAlert, FlaskConical, Gauge, Zap } from "lucide-react";
import { request, errorMessage } from "../session";
import { pathFor, type Command, type Device, type Sensors } from "./model";

const normal: Sensors = {uptime_s: 15, power_cycle_count: 0, ambient_temp_c: 24, coil_temp_c: 9.4, power_watts: 1480, voltage_v: 231,
  compressor_current_a: 6.4, wifi_rssi_dbm: -58, fault_codes: [], local_interlock_ok:true, power_state: "on", mode: "cool"};
const packets = [
  {label: "Send normal AC telemetry", description: "1,480 W · coil 9.4 °C · 231 V", readings: normal, Icon: Gauge},
  {label: "Inject compressor stall", description: "42 W · coil 29 °C · E4", readings: {...normal, power_watts: 42, coil_temp_c: 29, compressor_current_a: 0.2, fault_codes: ["E4"]}, Icon: CircleAlert},
  {label: "Inject voltage surge", description: "274 V · OVERHEAT · urgent escalation", readings: {...normal, voltage_v: 274, fault_codes: ["OVERHEAT"]}, Icon: Zap},
];
type Ack = {bootId: string; executionId: string; measuredAtMs: number; readings: Sensors};
export function Probe({device, refresh, pair}: {device?: Device; refresh: () => void; pair: () => void}) {
  const boot = useRef(device?.bootId || crypto.randomUUID() as string);
  const retry = useRef<{command: Command; payload: Ack} | null>(null);
  const [busy,setBusy] = useState(false);
  const [status,setStatus] = useState("");
  const [error,setError] = useState("");
  async function run(action: () => Promise<string>) {
    setBusy(true); setStatus(""); setError("");
    try {setStatus(await action()); refresh();}
    catch (cause) {setError(errorMessage(cause));} finally {setBusy(false);}
  }
  function send(readings: Sensors) {
    if (!device?.probe) return;
    void run(async () => {
      if (retry.current) throw new Error("A command acknowledgement is awaiting retry. Acknowledge it before sending a newer sample.");
      const result = await request<{messageId: string}>("/api/iot/telemetry", {data: {
        deviceId: device.id, eventId: crypto.randomUUID(), bootId: boot.current, measuredAtMs: Date.now(), readings,
      }});
      return "Packet accepted · Pub/Sub message " + result.messageId;
    });
  }
  function acknowledge() {
    if (!device?.probe) return;
    void run(async () => {
      const prefix = pathFor(device.id) + "/commands";
      const command = retry.current?.command || (await request<{commands: Command[]}>(prefix + "/pending")).commands[0];
      if (!command) return "No remote command is awaiting execution.";
      let payload = retry.current?.payload;
      if (!payload) {
        if (["SOFT_RESET","POWER_CYCLE"].includes(command.type)) boot.current = crypto.randomUUID();
        const readings: Sensors = {...normal, uptime_s: command.type === "SOFT_RESET" ? 0 : 15};
        if (command.type === "POWER_CYCLE") readings.power_cycle_count = Number(device.readings?.power_cycle_count || 0) + 1;
        if (command.type === "IR_POWER_TOGGLE") readings.power_state = device.readings?.power_state === "on" ? "off" : "on";
        if (command.type === "IR_SET_MODE") readings.mode = String(command.parameters?.mode);
        if (command.type === "IR_SET_TEMP") readings.setpoint_c = Number(command.parameters?.temperature_c);
        if (command.type === "IR_SET_FAN_SPEED") readings.fan_speed = String(command.parameters?.fan_speed);
        payload = {executionId: crypto.randomUUID(), bootId: boot.current, measuredAtMs: Date.now(), readings};
        retry.current = {command,payload};
      }
      const {command: after} = await request<{command: Command}>(prefix + "/" + encodeURIComponent(command.id) + "/ack", {data: payload});
      retry.current = null;
      return "Probe acknowledged " + command.type + " · " + after.status + (after.roundTripMs != null ? " · " + after.roundTripMs + " ms" : "");
    });
  }
  return <section className="iot-card iot-probe"><div className="iot-section-heading"><div className="iot-section-icon"><FlaskConical/></div><div><h2>Live Hardware Telemetry Probe</h2><p>Simulated appliance readings travel through the live HTTP, Pub/Sub and Firestore pipeline.</p></div></div>
    {device?.probe ? <><p className="iot-hint">Fault injections can email this device’s owner. A surge can also create an urgent safety escalation.</p>
      <div className="iot-probe-grid">{packets.map(p => <button key={p.label} disabled={busy || !device.keyActive} onClick={() => send(p.readings)}><p.Icon size={18}/><strong>{p.label}</strong><small>{p.description}</small></button>)}
      <button disabled={busy || !device.keyActive} onClick={acknowledge}><CheckCheck size={18}/><strong>Acknowledge pending command</strong><small>Execute on this simulated bridge</small></button></div></>
      : <button className="iot-secondary" onClick={pair}>Pair a test probe</button>}
    {status && <p className="iot-result" role="status">{status}</p>}{error && <p className="iot-error" role="alert">{error}</p>}</section>;
}
