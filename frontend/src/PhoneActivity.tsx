import { useEffect, useState } from "react";
import { ApiError, clockTime, errorMessage, request } from "./session";

type PhoneCall = {
  callReference: string;
  updatedAt: string;
  events: { tool: string; status: string; reference?: string | null; turn: string }[];
};

export function PhoneActivity({ visible }: { visible: boolean }) {
  const [open, setOpen] = useState(false);
  const [calls, setCalls] = useState<PhoneCall[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open || !visible) return;
    const ctl = new AbortController();
    let timer = 0;
    async function refresh() {
      try {
        const data = await request<{ calls: PhoneCall[] }>("/api/supervisor/phone-calls", { signal: ctl.signal });
        if (ctl.signal.aborted) return;
        setCalls(data.calls);
        setError("");
      } catch (err) {
        if (ctl.signal.aborted) return;
        setError(errorMessage(err));
        if (err instanceof ApiError && [401, 403].includes(err.status)) {
          setCalls(null);
          return;
        }
      }
      timer = window.setTimeout(refresh, 10_000);
    }
    void refresh();
    return () => { ctl.abort(); window.clearTimeout(timer); };
  }, [visible, open]);
  return (
    <details className="card connector-details phone-activity" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Telephone MCP activity</summary>
      {error && <p role="alert" className="error-text">{error}</p>}
      {!error && calls === null && <p className="muted">Loading telephone activity…</p>}
      {calls?.length === 0 && <p className="muted">No telephone tool calls have been recorded.</p>}
      {calls?.map((call) => (
        <section key={call.callReference} aria-label={"Call " + call.callReference}>
          <h3>Call {call.callReference} <small className="muted"><time dateTime={call.updatedAt}>{clockTime(call.updatedAt)}</time></small></h3>
          <ol>
            {call.events.map((item, index) => (
              <li key={item.turn + "-" + index}><code>{item.tool}</code> · {item.status}
                {item.reference && <> · <code>{item.reference}</code></>}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </details>
  );
}
