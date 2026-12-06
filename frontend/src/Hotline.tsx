import { useEffect, useRef, useState } from "react";
import { Phone } from "lucide-react";
import { errorMessage, request } from "./session";

type Code = { code: string; expiresInSeconds: number; phoneEnding: string };
const label = "24/7 Google-Hosted US Voice Hotline";

export default function Hotline({
  number,
  card = false,
  canVerify = false,
}: {
  number: string | null;
  card?: boolean;
  canVerify?: boolean;
}) {
  const [code, setCode] = useState<Code | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!code) return;
    const timer = window.setTimeout(() => {
      setCode(null);
      setError("This code expired. Request a new one.");
    }, code.expiresInSeconds * 1000);
    return () => window.clearTimeout(timer);
  }, [code]);

  async function verify() {
    setBusy(true);
    setError("");
    try {
      const result = await request<Code>("/api/me/phone-code", { data: {} });
      if (dialog.current?.open) setCode(result);
    } catch (e) {
      if (dialog.current?.open) setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  if (!number) return null;
  const dialLink = (
    <a className="hotline-link" href={"tel:" + number}>
      <Phone size={17} aria-hidden="true" />
      <span>
        <span className="hotline-label">{label}</span>
        <strong>{number.replace(/^(\+1)(\d{3})(\d{3})(\d{4})$/, "$1 ($2) $3-$4")}</strong>
      </span>
    </a>
  );

  if (card) {
    return (
      <section className="card hotline-card" aria-label="Phone support">
        {dialLink}
        <p>Call from the number on your service profile to check a ticket or arrange a visit.</p>
      </section>
    );
  }

  return (
    <div className="hotline">
      {dialLink}
      {canVerify && (
        <>
          <button className="text-link" onClick={() => dialog.current?.showModal()}>Verify phone call</button>
          <dialog className="call-verification" ref={dialog} aria-labelledby="verify-phone-title"
            onClose={() => { setCode(null); setError(""); }}>
            <h2 id="verify-phone-title">Verify your phone call</h2>
            <p>Call the hotline from your saved phone number. When Vylkor asks, give it the one-time code.</p>
            {code && <p role="status">For your number ending in {code.phoneEnding}
              <strong className="phone-code">{code.code}</strong>Valid for five minutes.</p>}
            {error && <p role="alert">{error}</p>}
            <button className="primary-btn" onClick={() => void verify()} disabled={busy}>
              {busy ? "Requesting…" : code ? "Replace code" : "Get code"}
            </button>
            <button className="neutral-btn" onClick={() => dialog.current?.close()}>Close</button>
          </dialog>
        </>
      )}
    </div>
  );
}
