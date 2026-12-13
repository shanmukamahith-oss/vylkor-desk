import { useCallback, useEffect, useState } from "react";
import { errorMessage, request } from "../session";

export const registryPath = "/api/iot/devices";
export const applianceTypes = [
  ["AC", "Air conditioner"], ["refrigerator", "Refrigerator"], ["washing machine", "Washing machine"],
  ["television", "Television"], ["microwave", "Microwave"], ["water purifier", "Water purifier"],
  ["water heater", "Water heater"], ["kitchen chimney and hob", "Kitchen chimney / hob"],
  ["dishwasher", "Dishwasher"], ["air cooler and fans", "Air cooler / fan"], ["inverter and UPS", "Inverter / UPS"],
  ["motors and water pumps", "Motor / water pump"],
];
export const modes = {wifi: "Wi-Fi sensor / smart plug", ir: "Android IR bridge", browser: "Browser collector"};
export type Mode = keyof typeof modes;
export type Sensors = Record<string, number | string | string[] | boolean | undefined>;
export type Device = {
  id: string; appliance: string; brand: string; model: string; room: string; bridgeMode: Mode;
  probe: boolean; capabilities: string[]; online: boolean; keyActive: boolean;
  activeAlert: {severity: string; summary?: string; diagnosis?: string} | null; readings: Sensors;
  safetyLock?: boolean; lastSeenAt: string | null; lastPubsubAt: string | null; bootId: string | null;
};
export type Command = {id: string; type: string; status: string; parameters?: Record<string, unknown>;
  createdAt: string; roundTripMs?: number; bootId?: string};
export type Reading = {id: string; measuredAtMs: number; readings: Sensors; receivedAt?: string};
export type Detail = {device: Device; commands: Command[]; readings: Reading[]};
export type Registration = {device: Device; apiKey: string};
export const pathFor = (id: string) => registryPath + "/" + encodeURIComponent(id);
export const deviceName = (d: Device) => [d.brand, d.model || d.appliance].filter(Boolean).join(" ");
export const bridgeName = (d: Device) => d.probe ? "HTTP test probe" : modes[d.bridgeMode];
export function reading(v: Sensors[string], unit = "") {
  if (v === undefined || v === null) return "—";
  if (Array.isArray(v)) return v.length ? v.join(" · ") : "Clear";
  return String(v) + (unit ? " " + unit : "");
}
export function time(value?: string | number | null) {
  if (!value) return "Awaiting event";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Awaiting event" : date.toLocaleString(undefined, {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", second:"2-digit"});
}
export function useTwinFeed<T>(path: string, interval = 4000) {
  const [value, setValue] = useState<{path: string; data?: T; error?: string}>({path: ""});
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(x => x + 1), []);
  useEffect(() => {
    if (!path) return;
    const stop = new AbortController();
    let fetching = false;
    async function fetchData() {
      if (fetching || document.hidden || stop.signal.aborted) return;
      fetching = true;
      try {
        const data = await request<T>(path, {signal: stop.signal});
        if (!stop.signal.aborted) setValue({path, data});
      } catch (cause) {
        if (!stop.signal.aborted) setValue(last => ({path, data: last.path === path ? last.data : undefined, error: errorMessage(cause)}));
      } finally { fetching = false; }
    }
    void fetchData();
    const timer = window.setInterval(fetchData, interval);
    document.addEventListener("visibilitychange", fetchData);
    return () => { stop.abort(); clearInterval(timer); document.removeEventListener("visibilitychange", fetchData); };
  }, [path, revision, interval]);
  return {data: value.path === path ? value.data : undefined, error: value.path === path ? value.error : undefined, refresh};
}
export const metrics = [
  ["ambient_temp_c", "Ambient temperature", "°C"], ["coil_temp_c", "Coil temperature", "°C"],
  ["power_watts", "Power draw", "W"], ["voltage_v", "Supply voltage", "V"],
  ["compressor_current_a", "Compressor current", "A"], ["refrigerant_pressure_psi", "Refrigerant pressure", "psi"],
  ["wifi_rssi_dbm", "Wi-Fi signal", "dBm"], ["fault_codes", "Fault codes", ""],
  ["uptime_s", "Collector uptime", "s"], ["firmware_version", "Firmware", ""],
  ["network_online", "Network online", ""], ["network_rtt_ms", "Network round trip", "ms"], ["setpoint_c", "Set temperature", "°C"], ["fan_speed", "Fan speed", ""], ["power_state", "Power state", ""], ["mode", "Operating mode", ""],
] as const;
export function alertLink(d: Device) { return "/?deviceAlert=" + encodeURIComponent(d.id) + "#desk"; }
