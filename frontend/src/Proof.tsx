import { BookOpenCheck, ExternalLink } from "lucide-react";
import type { Receipt, ToolAction } from "./session";
import { clockTime } from "./session";

function zendeskTicketNumber(url: URL) {
  if (
    url.protocol !== "https:" || url.username || url.password || url.port ||
    url.search || url.hash || !/^[a-z0-9-]+\.zendesk\.com$/.test(url.hostname)
  ) return null;
  return /^\/(?:agent\/tickets|hc\/requests)\/([1-9]\d*)$/.exec(url.pathname)?.[1] ?? null;
}

export function zendeskTicketLink(receipt: Receipt) {
  if (!receipt.proofUrl) return null;
  try {
    const url = new URL(receipt.proofUrl);
    const number = zendeskTicketNumber(url);
    return number && receipt.externalId === "ZD-" + number
      ? { href: url.href, label: "#ZD-" + number }
      : null;
  } catch {
    return null;
  }
}

export function safeProofUrl(value: unknown) {
  if (typeof value !== "string" || !value) return null;
  try {
    const u = new URL(value);
    if (u.protocol !== "https:" || u.username || u.password) return null;
    const trusted = ["google.com", "googleapis.com"];
    if (
      !zendeskTicketNumber(u) && u.origin !== location.origin &&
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
export function ProofLink({ url, label }: { url: unknown; label: string }) {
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

function idOf(receipt: Receipt) {
  if (receipt.externalId != null && String(receipt.externalId))
    return String(receipt.externalId);
  return "";
}
export function ReceiptProof({ receipt }: { receipt: Receipt }) {
  const access = receipt.data?.proofAccess;
  const id = idOf(receipt);
  const ticket = zendeskTicketLink(receipt);
  return (
    <div className="receipt-proof">
      {receipt.provider && <span>{receipt.provider}</span>}
      {ticket ? <ProofLink url={ticket.href} label={ticket.label} /> : id && <code title="Provider reference">{id}</code>}
      {receipt.proofUrl && !id.startsWith("ZD-") && (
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
  const sourceLabel = "Provider-confirmed action";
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
