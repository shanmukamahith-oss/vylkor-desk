import {
  BookOpenCheck,
  ChevronDown,
  ExternalLink,
  PlugZap,
} from "lucide-react";
import type { ConnectorReport, Receipt, ToolAction } from "./session";
import { clockTime } from "./session";

export function safeProofUrl(value: unknown) {
  if (typeof value !== "string" || !value) return null;
  try {
    const u = new URL(value);
    if (u.protocol !== "https:" || u.username || u.password) return null;
    const trusted = ["google.com", "googleapis.com", "zendesk.com"];
    if (
      u.origin !== location.origin &&
      !trusted.some(
        (host) => u.hostname === host || u.hostname.endsWith("." + host),
      )
    )
      return null;
    return u.href;
  } catch {
    return null;
  }
}
function ProofLink({ url, label }: { url: unknown; label: string }) {
  const href = safeProofUrl(url);
  return href ? (
    <a
      className="proof-link"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
    >
      {label}
      <ExternalLink size={12} />
    </a>
  ) : null;
}

export function ConnectorBar({
  report,
  error,
  onRefresh,
}: {
  report: ConnectorReport | null;
  error: string;
  onRefresh: () => void;
}) {
  const links = report?.proofLinks;
  return (
    <section className="provider-status" aria-label="Live connector status">
      <details>
        <summary>
          <span className="provider-status-title">
            <PlugZap size={15} /> Live connectors
          </span>
          <span className="connector-count">
            {report
              ? report.connectors.filter((c) => c.status === "verified")
                  .length +
                " / " +
                report.connectors.length +
                " verified"
              : error
                ? "Status unavailable"
                : "Checking"}
          </span>
          <ChevronDown size={14} />
        </summary>
        <div className="provider-details">
          {error && <p role="status">{error}</p>}
          <dl>
            {report?.connectors.map((c) => (
              <div key={c.id}>
                <dt>{c.label || c.id}</dt>
                <dd>
                  <span className={"provider-health " + c.status}>
                    <i />
                    {c.status === "verified"
                      ? "Verified live"
                      : c.status === "configured"
                        ? "Configured"
                        : "Unavailable"}
                  </span>
                  {c.verifiedAt && (
                    <small>Checked {clockTime(c.verifiedAt)}</small>
                  )}
                  {c.detail && <small>{c.detail}</small>}
                </dd>
              </div>
            ))}
          </dl>
          <button className="plain-link" onClick={onRefresh}>
            Refresh status
          </button>
        </div>
      </details>
      {!!report?.connectors.length && (
        <ul className="status-chips">
          {report.connectors.map((c) => (
            <li
              key={c.id}
              className={"provider-health " + c.status}
              title={c.detail || c.label}
            >
              <i />
              <strong>{c.label || c.id}</strong>
              <span>
                {c.status === "verified"
                  ? "Verified live"
                  : c.status === "configured"
                    ? "Configured"
                    : "Unavailable"}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="public-proofs" aria-label="Public demo evidence">
        {links?.folder && (
          <ProofLink url={links.folder} label="Public evidence folder" />
        )}
        {links?.sheet && <ProofLink url={links.sheet} label="Service ledger" />}
        {links?.doc && <ProofLink url={links.doc} label="Service document" />}
        {links?.slides && (
          <ProofLink url={links.slides} label="Weekly slides" />
        )}
      </div>
    </section>
  );
}
function idOf(receipt: Receipt) {
  if (receipt.externalId != null && String(receipt.externalId))
    return String(receipt.externalId);
  return "";
}
export function ReceiptProof({ receipt }: { receipt: Receipt }) {
  const access = receipt.data?.proofAccess;
  const id = idOf(receipt);
  return (
    <div className="receipt-proof">
      {receipt.provider && <span>{receipt.provider}</span>}
      {id && <code title="Provider reference">{id}</code>}
      {receipt.proofUrl && (
        <ProofLink
          url={receipt.proofUrl}
          label={
            access === "public"
              ? "Open public proof"
              : access === "owner"
                ? "Open provider record · owner access"
                : access === "private"
                  ? "Open private record"
                  : "Open provider record"
          }
        />
      )}
      {receipt.error && <span className="proof-error">{receipt.error}</span>}
    </div>
  );
}
export function ActionProof({ action }: { action: ToolAction }) {
  const result = action.payload?.result;
  const receipt: Receipt = {
    ...result,
    ...action,
    provider: result?.provider || action.provider,
    externalId: action.externalId || result?.externalId,
    proofUrl: action.proofUrl || result?.proofUrl,
    data: action.data || result?.data,
  };
  const sourceMode = String(
    result?.sourceMode || receipt.data?.sourceMode || "",
  );
  const sourceLabel =
    sourceMode === "firestore-device-state"
      ? "Firestore prototype device state"
      : ["local-export", "illustrative-prototype-policy"].includes(sourceMode)
        ? "Local SOP source"
        : "Provider-confirmed action";
  const started = action.startedAt || action.time;
  const finished =
    action.finishedAt ||
    (action.status !== "Running"
      ? action.timestamp || result?.timestamp
      : undefined);
  const steps = Array.isArray(result?.steps)
    ? result.steps
    : Array.isArray(receipt.data?.steps)
      ? (receipt.data.steps as Receipt[])
      : [];
  return (
    <div className="action-audit">
      <div className="audit-times">
        <span>
          Started <time>{clockTime(started)}</time>
        </span>
        {finished && (
          <span>
            Finished <time>{clockTime(finished)}</time>
          </span>
        )}
      </div>
      {action.mode === "live" && (
        <div className="verified-source">
          <BookOpenCheck size={13} />
          {receipt.success === true
            ? sourceLabel
            : receipt.success === false
              ? "Provider action needs review"
              : "Awaiting provider confirmation"}
        </div>
      )}
      <ReceiptProof receipt={receipt} />
      {typeof result?.confirmation === "string" && (
        <p className="audit-confirmation">{result.confirmation}</p>
      )}
      {!!steps.length && (
        <ol className="proof-steps">
          {steps.map((step, i) => (
            <li key={i}>
              <div>
                <strong>{step.name || step.provider || "Provider step"}</strong>
                <span>
                  {step.status || (step.success ? "Confirmed" : "Needs review")}
                </span>
              </div>
              <ReceiptProof receipt={step} />
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
