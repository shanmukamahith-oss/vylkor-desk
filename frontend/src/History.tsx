import { useEffect, useState } from "react";
import { CalendarDays, Headphones, RefreshCw, Ticket } from "lucide-react";
import {
  errorMessage,
  request,
  visitTime,
} from "./session";
import type { Records, RecordItem } from "./session";

export default function History({
  onService,
}: {
  onService: () => void;
}) {
  const [records, setRecords] = useState<Records | null>(null),
    [error, setError] = useState(""),
    [load, setLoad] = useState(0);
  useEffect(() => {
    const cancel = new AbortController();
    setError("");
    void request<Records>("/api/me/tickets", { signal: cancel.signal })
      .then((data) => {
        if (!cancel.signal.aborted) setRecords(data);
      })
      .catch((e) => {
        if (!cancel.signal.aborted) setError(errorMessage(e));
      });
    return () => cancel.abort();
  }, [load]);
  const groups = [
    { key: "bookings", title: "Specialist visits", Icon: CalendarDays },
    { key: "tickets", title: "Service tickets", Icon: Ticket },
    { key: "escalations", title: "Supervisor cases", Icon: Headphones },
  ] as const;
  const render = (item: RecordItem, index: number) => {
    const id = item.ticketId || item.reference || item.id || "";
    return (
      <li key={[id, index].join("-")}>
        <div>
          <strong>
            {item.appliance || item.category || id || "Service record"}
          </strong>
          {id && (item.appliance || item.category) && <small>{id}</small>}
          {item.slot && <small>Visit · {visitTime(item.slot)}</small>}
          {(item.route || item.queue) && (
            <small>{item.route || item.queue}</small>
          )}
          {item.latestUpdate && typeof item.latestUpdate === "string" && (
            <small>{item.latestUpdate}</small>
          )}
          {!!item.staffUpdates?.length && <details><summary>Staff updates ({item.staffUpdates.length})</summary>
            {item.staffUpdates.map((update, i) => <div key={i}>
              <strong>{update.team} · {update.status}</strong><p style={{whiteSpace: "pre-wrap"}}>{update.message}</p>
              <small>{visitTime(update.createdAt)} · {update.emailStatus === "accepted" ? "Emailed" : "Email pending"}</small>
            </div>)}
          </details>}
        </div>
        <div className="record-status">
          <span className="status-pill">
            {item.status || item.state || "Recorded"}
          </span>
          {(item.updatedAt || item.createdAt) && (
            <small>{visitTime(item.updatedAt || item.createdAt)}</small>
          )}
        </div>
      </li>
    );
  };
  return (
    <>
      <div className="page-intro intro-actions">
        <div>
          <h1>My tickets &amp; bookings</h1>
          <p>
            Visit times, service progress and supervisor updates for your
            account.
          </p>
        </div>
        <button className="neutral-btn" onClick={() => setLoad((v) => v + 1)}>
          <RefreshCw size={15} />
          Refresh
        </button>
      </div>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {!records && !error && <p role="status">Loading your records…</p>}
      {records && groups.every((g) => !records[g.key]?.length) ? (
        <section className="card empty-state">
          <Ticket size={32} />
          <h2>No service records yet</h2>
          <p>Your tickets and confirmed visits will appear here.</p>
          <button className="primary-btn" onClick={onService}>
            Contact the service desk
          </button>
        </section>
      ) : (
        records &&
        groups.map(({ key, title, Icon }) => (
          <section className="card history-group" key={key}>
            <h2>
              <Icon size={20} />
              {title}
            </h2>
            {records[key]?.length ? (
              <ul>{records[key].map(render)}</ul>
            ) : (
              <p>No {title.toLowerCase()}.</p>
            )}
          </section>
        ))
      )}
    </>
  );
}
