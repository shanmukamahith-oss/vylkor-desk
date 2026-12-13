import { useCallback, useEffect, useState } from "react";
import { ApiError, errorMessage, readEvents, request } from "./session";

export const languages = ["English", "Hindi", "Tamil", "Telugu", "Kannada", "Malayalam", "Marathi", "Bengali"];
export type Callback = { id: string; slot: string; appliance: string; issue: string; language: string;
  status: string; calendarUrl?: string; answerChannel?: string };
export type Job = { reference: string; ticketId?: string; slot?: string; status: string; customerName?: string;
  iotDevice?: {deviceId: string; name: string; source: string; appliance: string; faultCodes?: string[]; voltageV?: number; powerWatts?: number; coilTempC?: number; observedAt?: string; severity?: string};
  phone?: string; mapsUrl?: string; appliance?: string; issue?: string; technicianEmail?: string;
  completionOtp?: string; receiptStatus?: string; partsCost?: number; serviceCost?: number };
export type Items<T> = { items: T[] };
export function useDeskData<T>(path: string, mode: "stream" | "poll" | "once" = "once", enabled = true) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(value => value + 1), []);
  useEffect(() => {
    if (!enabled) return;
    const ctl = new AbortController();
    let timer: number;
    const update = (next: T) => {
      if (!ctl.signal.aborted) { setData(next); setError(""); }
    };
    async function read() {
      try {
        update(await request<T>(path, { signal: ctl.signal }));
        if (mode === "stream" && !ctl.signal.aborted)
          await readEvents<T>(path + "/events", ctl.signal, update);
      } catch (e) {
        if (ctl.signal.aborted) return;
        if (e instanceof ApiError && [401, 403].includes(e.status)) {
          setData(null); setError(e.message); return;
        }
        setError(errorMessage(e));
      }
      if (!ctl.signal.aborted && mode !== "once")
        timer = window.setTimeout(read, mode === "stream" ? 3000 : 15000);
    }
    void read();
    return () => { ctl.abort(); window.clearTimeout(timer); };
  }, [path, mode, revision, enabled]);
  return { data, error, refresh };
}
export function istInput(date: Date) {
  return new Date(date.getTime() + 330 * 60_000).toISOString().slice(0, 16);
}
export function istSlot(input: string) {
  return input + ":00+05:30";
}
